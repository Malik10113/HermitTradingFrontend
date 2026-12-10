#!/usr/bin/env python3
"""Fetch wallet activity and snapshot checkpoints from Polymarket's Data API v2.

The on-chain ledger (:mod:`backend.data.copy_trade.onchain`) replays a wallet's
``/v2/activity`` history and reconciles it against end-of-day
``/v2/positions/snapshot`` checkpoints.  This script performs that fetch:
resumable, rate limited, deterministic and free of network calls in tests --
the HTTP call is an injectable ``transport(path, params) -> dict``.

Usage:
    uv run python scripts/fetch_wallet_inventory.py --membership <path>
    uv run python scripts/fetch_wallet_inventory.py --wallets <path> --dry-run
    uv run python scripts/fetch_wallet_inventory.py --membership <path> --resume
    uv run python scripts/fetch_wallet_inventory.py --wallets <path> --page-size 250
    uv run python scripts/fetch_wallet_inventory.py --wallets <path> --workers 4

Research only: no orders, no venue credentials, no profitability claim.
"""

from __future__ import annotations

import argparse
import calendar
import http.client
import hashlib
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date as Date
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.data.copy_trade.onchain import (  # noqa: E402
    ACTIVITY_COLUMNS,
    ACTIVITY_SCHEMA,
    ACTIVITY_TYPES,
    SNAPSHOT_COLUMNS,
    SNAPSHOT_SCHEMA,
)

__all__ = [
    "API_BASE",
    "FETCH_SCHEMA",
    "MAX_ATTEMPTS",
    "MAX_WORKERS",
    "MIN_WORKERS",
    "RETRY_BACKOFF",
    "TransportError",
    "_RateLimiter",
    "_fetch_activity",
    "_fetch_snapshots",
    "_load_wallets",
    "_month_end_dates",
    "_write_outputs",
    "main",
    "run",
]

ROOT = Path(__file__).resolve().parents[1]

API_BASE = "https://data-api.polymarket.com/v2"
FETCH_SCHEMA = "copy_trade_onchain_fetch_v1"
#: v2 keeps one ``pending`` entry per unfinished wallet, so a run that fails
#: mid-wallet resumes every wallet from its own cursor instead of restarting the
#: single in-flight one.  v1 carried a lone ``current`` slot and is still read.
CHECKPOINT_SCHEMA = "copy_trade_onchain_checkpoint_v2"
CHECKPOINT_SCHEMA_V1 = "copy_trade_onchain_checkpoint_v1"

DEFAULT_OUT_DIR = ROOT / "var" / "onchain"
DEFAULT_MEMBERSHIP = ROOT / "var" / "factors" / "walkforward_consistency.json"

ACTIVITY_PATH = "/activity"
SNAPSHOT_PATH = "/positions/snapshot"
STATUS_PATH = "/status"

ACTIVITY_LIMIT = 1000
SNAPSHOT_LIMIT = 1000
#: Page size is a CLI knob; smaller pages mean a slow page loses less work.
DEFAULT_PAGE_SIZE = 500
MIN_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000
MAX_ATTEMPTS = 5
#: Backoff between attempts, indexed by the attempt that just failed.
RETRY_BACKOFF: tuple[float, ...] = (1.0, 2.0, 4.0, 8.0, 16.0)
RETRY_AFTER_CAP_S = 60.0
#: A 429 pauses every worker, but only briefly: the offender waits out Retry-After
#: on its own, while the shared schedule is nudged by at most this much. Letting
#: Retry-After advance the global slot turned one throttle into a minute-long
#: freeze for all workers, repeatedly.
GLOBAL_429_PAUSE_S = 5.0
REQUEST_TIMEOUT_S = 60.0
#: The edge answers 403 to the default urllib agent; name the tool instead.
USER_AGENT = "hermit-research/1.0 (local personal research; data-api v2)"

MIN_RPS = 1
MAX_RPS = 20
DEFAULT_RPS = 15

#: Wallets are independent, so the acquisition can fan out across a small pool.
#: Every worker shares one token bucket, so the request rate does not change with
#: the worker count -- only the latency overlap does.
MIN_WORKERS = 1
MAX_WORKERS = 8
DEFAULT_WORKERS = 1

#: Default checkpoint window: the last day of every month from 2024-08 to
#: 2026-10 inclusive (the study's activity window).
WINDOW_START = (2024, 8)
WINDOW_END = (2026, 10)

ADDRESS_RE = re.compile(r"^0x[0-9a-f]{40}$")

_ACTIVITY_DTYPES: Mapping[str, pl.DataType] = {
    "wallet": pl.Utf8,
    "timestamp": pl.Int64,
    "type": pl.Utf8,
    "condition_id": pl.Utf8,
    "token_id": pl.Utf8,
    "side": pl.Utf8,
    "size": pl.Float64,
    "usdc_size": pl.Float64,
    "price": pl.Float64,
    "outcome_index": pl.Int64,
    "transaction_hash": pl.Utf8,
    "event_slug": pl.Utf8,
    "title": pl.Utf8,
}

_SNAPSHOT_DTYPES: Mapping[str, pl.DataType] = {
    "wallet": pl.Utf8,
    "date": pl.Utf8,
    "asset": pl.Utf8,
    "condition_id": pl.Utf8,
    "outcome": pl.Utf8,
    "size": pl.Float64,
    "avg_price": pl.Float64,
    "cost_basis": pl.Float64,
    "value": pl.Float64,
}

#: Raw API field -> canonical column.  The first name that is present wins; the
#: sibling loader renames ``proxy_wallet`` to ``wallet`` and treats the snapshot
#: ``asset`` as the token id, so both spellings are accepted here.
_ACTIVITY_ALIASES: Mapping[str, tuple[str, ...]] = {
    "wallet": ("wallet", "proxy_wallet", "proxyWallet"),
    "timestamp": ("timestamp",),
    "type": ("type",),
    "condition_id": ("condition_id", "conditionId"),
    "token_id": ("token_id", "asset"),
    "side": ("side",),
    "size": ("size",),
    "usdc_size": ("usdc_size", "usdcSize"),
    "price": ("price",),
    "outcome_index": ("outcome_index", "outcomeIndex"),
    "transaction_hash": ("transaction_hash", "transactionHash"),
    "event_slug": ("event_slug", "eventSlug"),
    "title": ("title",),
}

_SNAPSHOT_ALIASES: Mapping[str, tuple[str, ...]] = {
    "wallet": ("wallet", "proxy_wallet", "proxyWallet"),
    "date": ("date",),
    "asset": ("asset", "token_id"),
    "condition_id": ("condition_id", "conditionId"),
    "outcome": ("outcome",),
    "size": ("size",),
    "avg_price": ("avg_price", "avgPrice"),
    "cost_basis": ("cost_basis", "costBasis"),
    "value": ("value",),
}

class TransportError(RuntimeError):
    """A failed HTTP exchange, carrying the status and the ``Retry-After`` hint."""

    def __init__(self, status: int, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(f"HTTP {status}: {message}")
        self.status = int(status)
        self.retry_after = retry_after


class UsageError(RuntimeError):
    """A bad invocation: reported as one stderr line and exit ``2``."""


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------


def _retry_after_seconds(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return max(float(str(value).strip()), 0.0)
    except (TypeError, ValueError):
        return None


def _default_transport(
    base: str = API_BASE, *, timeout: float = REQUEST_TIMEOUT_S
) -> Callable[[str, Mapping[str, Any]], dict[str, Any]]:
    """``urllib`` transport; the only place in this module that opens a socket."""

    def transport(path: str, params: Mapping[str, Any]) -> dict[str, Any]:
        query = urlparse.urlencode(
            {key: value for key, value in params.items() if value is not None}
        )
        url = f"{base}{path}" + (f"?{query}" if query else "")
        # The API's edge rejects the default ``Python-urllib/x.y`` agent with a
        # 403, so the request names the tool and asks for JSON explicitly.
        request = urlrequest.Request(
            url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        )
        try:
            with urlrequest.urlopen(request, timeout=timeout) as response:
                body = response.read()
        except urlerror.HTTPError as exc:  # pragma: no cover - real network only
            header = exc.headers.get("Retry-After") if exc.headers else None
            raise TransportError(
                exc.code, str(exc.reason or "http error"), retry_after=_retry_after_seconds(header)
            ) from None
        except urlerror.URLError as exc:  # pragma: no cover - real network only
            raise TransportError(0, str(exc.reason)) from None
        except (OSError, http.client.HTTPException) as exc:
            # A reset mid-read arrives as ConnectionResetError / RemoteDisconnected,
            # neither of which is a URLError. Left unwrapped it escaped the per-wallet
            # handler and aborted the whole run, losing the in-flight page every time.
            raise TransportError(0, f"{type(exc).__name__}: {exc}") from None
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:  # pragma: no cover
            raise TransportError(0, f"invalid JSON: {exc}") from None
        if not isinstance(payload, dict):
            raise TransportError(0, "response is not a JSON object")
        return payload

    return transport


class _RateLimiter:
    """One shared token bucket across every endpoint and every wallet worker.

    ``acquire`` and ``sleep`` both hold a lock for the whole reservation, so the
    combined request rate across workers can never exceed ``rps``: a worker
    cannot reserve a slot while another is sleeping through its own.  The
    optional ``on_acquire`` hook fires after a slot is reserved, still under the
    lock, so a test can timestamp acquisitions without racing the scheduler.
    """

    def __init__(
        self,
        rps: int,
        *,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        on_acquire: Callable[[], None] | None = None,
    ) -> None:
        if not MIN_RPS <= int(rps) <= MAX_RPS:
            raise ValueError(f"rps must be between {MIN_RPS} and {MAX_RPS}")
        self._base_interval = 1.0 / float(rps)
        self._interval = self._base_interval
        #: Ceiling when the server keeps answering 429. It must exceed one second:
        #: the edge answers `retry-after: 5..30` on a penalised address, so a 1 s
        #: ceiling kept the run re-triggering the penalty instead of settling
        #: under it. This is the self-tuning range, not a target rate.
        self._max_interval = max(self._base_interval, RETRY_AFTER_CAP_S)
        self._sleep = sleep
        self._clock = clock
        self._on_acquire = on_acquire
        self._lock = threading.Lock()
        self._next = float("-inf")

    def acquire(self) -> None:
        with self._lock:
            now = self._clock()
            wait = self._next - now
            if wait > 0:
                self._sleep(wait)
                now = self._clock()
            self._next = max(now, self._next) + self._interval
            if self._on_acquire is not None:
                self._on_acquire()

    def penalise(self) -> None:
        """A 429: widen the spacing until the server stops refusing."""

        with self._lock:
            self._interval = min(self._interval * 1.5, self._max_interval)

    def reward(self) -> None:
        """A success: ease back toward the configured rate, never past it."""

        with self._lock:
            self._interval = max(self._interval * 0.95, self._base_interval)

    def sleep(self, seconds: float) -> None:
        if seconds > 0:
            with self._lock:
                self._sleep(seconds)
                self._next = max(self._next, self._clock() + self._interval)


def _request(
    transport: Callable[[str, Mapping[str, Any]], dict[str, Any]],
    limiter: _RateLimiter,
    counters: "_Counters",
    path: str,
    params: Mapping[str, Any],
    *,
    backoff_sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """One API call through the limiter, retried up to ``MAX_ATTEMPTS`` times.

    A ``429`` with ``Retry-After`` pauses *every* worker (the server asked the whole
    client to slow down). Any other failure backs off only the worker that hit it:
    routing a connection reset through the shared limiter advanced its next slot
    and stalled all workers, which is what made a four-worker run slower than one.
    """

    last: TransportError | None = None
    for attempt in range(MAX_ATTEMPTS):
        limiter.acquire()
        try:
            payload = transport(path, dict(params))
        except TransportError as exc:
            last = exc
            if attempt + 1 >= MAX_ATTEMPTS:
                break
            counters.bump("retries")
            delay = RETRY_BACKOFF[attempt]
            if exc.status == 429:
                limiter.penalise()
                if exc.retry_after is not None:
                    delay = max(min(exc.retry_after, RETRY_AFTER_CAP_S), delay)
                    limiter.sleep(min(delay, GLOBAL_429_PAUSE_S))
            backoff_sleep(delay)
            continue
        limiter.reward()
        return payload
    assert last is not None
    raise last


def _payload_rows(payload: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    rows = payload.get("data")
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise TransportError(0, "'data' is not a list")
    return [row for row in rows if isinstance(row, Mapping)]


def _next_cursor(payload: Mapping[str, Any]) -> str | None:
    pagination = payload.get("pagination")
    if not isinstance(pagination, Mapping):
        return None
    cursor = pagination.get("next_cursor")
    return str(cursor) if cursor else None


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def _display_path(path: Path) -> str:
    candidate = Path(path)
    try:
        return candidate.resolve().relative_to(ROOT).as_posix()
    except (OSError, ValueError):
        return candidate.as_posix()


def _read_json(path: Path, what: str) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise UsageError(f"{what} not found: {path}") from None
    except (OSError, json.JSONDecodeError) as exc:
        raise UsageError(f"{what} is not readable JSON: {path} ({exc})") from None


def _clean_wallet(value: Any) -> str:
    if not isinstance(value, str):
        raise UsageError("wallet list entries must be 0x-prefixed hex strings")
    wallet = value.strip().lower()
    if not ADDRESS_RE.fullmatch(wallet):
        raise UsageError(f"malformed wallet address: {value!r}")
    return wallet


def _membership_wallets(payload: Any, variant: str | None) -> list[str]:
    if not isinstance(payload, Mapping):
        raise UsageError("membership file must hold a JSON object")
    memberships = payload.get("memberships")
    if not isinstance(memberships, Mapping):
        raise UsageError("membership file has no 'memberships' object")
    if variant is not None:
        if variant not in memberships:
            raise UsageError(f"membership has no variant named {variant!r}")
        variants: Iterable[Any] = [memberships[variant]]
    else:
        variants = memberships.values()
    wallets: set[str] = set()
    for months in variants:
        if not isinstance(months, Mapping):
            raise UsageError("membership months must be an object of wallet lists")
        for month_wallets in months.values():
            if not isinstance(month_wallets, list):
                raise UsageError("membership month entries must be wallet lists")
            wallets.update(_clean_wallet(item) for item in month_wallets)
    return sorted(wallets)


def _load_wallets(
    *,
    membership: Path | None,
    variant: str | None,
    wallets_path: Path | None,
    preserve_order: bool = False,
) -> list[str]:
    """Lowercased, deduplicated wallet set, sorted unless ``preserve_order``.

    Order matters operationally, not statistically: processing cheap wallets first
    lets a long acquisition bank completions instead of spending its first hours on
    the multi-gigabyte histories. The default stays sorted so existing manifests and
    the wallet-list hash are unchanged unless the flag is passed explicitly.
    """

    if wallets_path is not None:
        payload = _read_json(Path(wallets_path), "wallet list")
        if not isinstance(payload, list):
            raise UsageError(f"wallet list must be a JSON array: {wallets_path}")
        ordered: list[str] = []
        seen: set[str] = set()
        for item in payload:
            wallet = _clean_wallet(item)
            if wallet not in seen:
                seen.add(wallet)
                ordered.append(wallet)
        if preserve_order:
            return ordered
        return sorted(seen)
    if membership is None:
        raise UsageError("--membership is required unless --wallets is given")
    payload = _read_json(Path(membership), "membership file")
    wallets = _membership_wallets(payload, variant)
    if not wallets:
        raise UsageError(f"membership file selected no wallets: {membership}")
    return wallets


def _month_end_dates(
    start: tuple[int, int] = WINDOW_START, end: tuple[int, int] = WINDOW_END
) -> list[str]:
    """Last day of every month in the closed window, ISO-8601 ``YYYY-MM-DD``."""

    dates: list[str] = []
    year, month = start
    while (year, month) <= end:
        last = calendar.monthrange(year, month)[1]
        dates.append(Date(year, month, last).isoformat())
        if month == 12:
            year, month = year + 1, 1
        else:
            month += 1
    return dates


def _parse_dates(raw: str | None) -> list[str]:
    if raw is None:
        return _month_end_dates()
    dates: list[str] = []
    for part in raw.split(","):
        text = part.strip()
        if not text:
            continue
        try:
            dates.append(Date.fromisoformat(text).isoformat())
        except ValueError:
            raise UsageError(f"invalid --dates entry: {part!r}") from None
    if not dates:
        raise UsageError("--dates selected no dates")
    return sorted(set(dates))


def _resolve_activity_scope(
    args: argparse.Namespace,
) -> tuple[tuple[str, ...], tuple[str, ...], bool]:
    """Resolve the activity-type scope from the CLI.

    Returns ``(scope_types, type_filter, include_deposits)``.  ``scope_types`` is
    the full, upper-case, sorted effective list that identifies the run;
    ``type_filter`` is the list to send as the ``type`` query parameter, empty
    when the whole vocabulary is requested (the API default, and what previous
    manifests already recorded).  ``include_deposits`` turns the API's
    ``exclude_deposits_withdrawals`` gate off.
    """

    raw = getattr(args, "activity_types", None)
    exclude_trades = bool(getattr(args, "exclude_trades", False))
    include_deposits = bool(getattr(args, "include_deposits", False))
    known = frozenset(ACTIVITY_TYPES)

    if raw is not None and exclude_trades:
        raise UsageError("--exclude-trades cannot be combined with --activity-types")

    if exclude_trades:
        selected = tuple(sorted(known - {"TRADE"}))
    elif raw is not None:
        chosen: set[str] = set()
        for part in raw.split(","):
            text = part.strip()
            if not text:
                continue
            wanted = text.upper()
            if wanted not in known:
                raise UsageError(f"unknown activity type: {text!r}")
            chosen.add(wanted)
        if not chosen:
            raise UsageError("--activity-types selected no types")
        selected = tuple(sorted(chosen))
    else:
        # No filter: today's default request, byte-compatible with the API.
        return tuple(sorted(known)), (), include_deposits

    # An explicit full-vocabulary selection is still "the full set": omit the
    # parameter rather than serialising every type back to the server.
    type_filter = () if frozenset(selected) == known else selected
    # Naming DEPOSIT/WITHDRAWAL explicitly is itself a request for them; the
    # bulk ``--exclude-trades`` shorthand is not, so it keeps the API's default
    # exclusion until ``--include-deposits`` says otherwise.
    if (
        not include_deposits
        and not exclude_trades
        and ({"DEPOSIT", "WITHDRAWAL"} & set(selected))
    ):
        include_deposits = True
    return selected, type_filter, include_deposits


# ---------------------------------------------------------------------------
# Staging
# ---------------------------------------------------------------------------


class _Staging:
    """Per-wallet JSONL staging, flushed before the checkpoint advances."""

    def __init__(self, root: Path, wallet: str) -> None:
        self.root = root
        self.wallet = wallet
        self.activity = root / f"activity-{wallet}.jsonl"
        self.snapshots = root / f"snapshots-{wallet}.jsonl"

    def reset(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        for path in (self.activity, self.snapshots):
            path.unlink(missing_ok=True)

    def append(self, path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
        if not rows:
            # Touch the file so a completed wallet with no rows is still a marker.
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(exist_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write("".join(json.dumps(dict(row), sort_keys=True) + "\n" for row in rows))
            handle.flush()
            os.fsync(handle.fileno())


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


# ---------------------------------------------------------------------------
# Shared run state
# ---------------------------------------------------------------------------


class _Counters:
    """Lock-guarded view of the request counters handed to the fetch helpers.

    Only the mutation surface is exposed: every bump goes through the run
    state's single lock, so parallel workers cannot lose an increment or
    interleave a read-modify-write.
    """

    def __init__(self, state: "_RunState") -> None:
        self._state = state

    def bump(self, key: str, amount: int = 1) -> None:
        self._state.bump(key, amount)

    def record_skipped(self, day: str) -> None:
        self._state.record_skipped(day)


class _RunState:
    """Everything a wallet worker mutates, behind one lock.

    ``pending``, ``completed_wallets``, the request counters and every
    ``checkpoint.json`` write are read or written only while the lock is held.
    The artifact writers that run after the wallet loop receive plain snapshots,
    so completion order can never leak into a file.
    """

    def __init__(
        self,
        *,
        checkpoint_path: Path,
        wallets: Sequence[str],
        dates: Sequence[str],
        completed: Sequence[str],
        pending: Mapping[str, Mapping[str, Any]],
        counters: Mapping[str, Any],
        scope_sha256: str | None = None,
        activity_types: Sequence[str] = (),
        include_deposits: bool = False,
    ) -> None:
        self._lock = threading.Lock()
        self._checkpoint_path = Path(checkpoint_path)
        self._wallets = list(wallets)
        self._dates = list(dates)
        self._scope_sha256 = scope_sha256
        self._activity_types = tuple(activity_types)
        self._include_deposits = bool(include_deposits)
        self._completed: list[str] = [str(wallet) for wallet in completed]
        self._pending: dict[str, dict[str, Any]] = {
            str(wallet): dict(entry) for wallet, entry in pending.items()
        }
        self._counters: dict[str, Any] = {
            "activity_pages": int(counters.get("activity_pages", 0)),
            "snapshot_pages": int(counters.get("snapshot_pages", 0)),
            "retries": int(counters.get("retries", 0)),
            "failed": [str(wallet) for wallet in counters.get("failed", [])],
            "skipped_dates": [str(day) for day in counters.get("skipped_dates", [])],
        }

    def counters_view(self) -> _Counters:
        return _Counters(self)

    # -- counter mutations -------------------------------------------------

    def bump(self, key: str, amount: int = 1) -> None:
        with self._lock:
            self._counters[key] = int(self._counters.get(key, 0)) + int(amount)

    def record_skipped(self, day: str) -> None:
        with self._lock:
            skipped = self._counters.setdefault("skipped_dates", [])
            if day not in skipped:
                skipped.append(day)

    # -- per-wallet state --------------------------------------------------

    def is_completed(self, wallet: str) -> bool:
        with self._lock:
            return wallet in self._completed

    def pending_entry(self, wallet: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._pending.get(wallet)
            return dict(entry) if entry is not None else None

    def set_pending(self, wallet: str, entry: Mapping[str, Any]) -> None:
        with self._lock:
            self._pending[wallet] = dict(entry)
            self._save_locked()

    def clear_pending(self, wallet: str) -> None:
        with self._lock:
            self._pending.pop(wallet, None)
            self._save_locked()

    def record_failure(self, wallet: str) -> None:
        """Keep the wallet's pending entry, mark it failed, and checkpoint."""

        with self._lock:
            if wallet not in self._counters["failed"]:
                self._counters["failed"].append(wallet)
            self._save_locked()

    def complete(self, wallet: str) -> None:
        with self._lock:
            self._pending.pop(wallet, None)
            if wallet not in self._completed:
                self._completed.append(wallet)
            failed = self._counters["failed"]
            if wallet in failed:
                failed.remove(wallet)
            self._save_locked()

    def save(self) -> None:
        with self._lock:
            self._save_locked()

    # -- snapshots ---------------------------------------------------------

    def counters_snapshot(self) -> dict[str, Any]:
        """Plain counters with ``failed`` in wallet order, not completion order."""

        with self._lock:
            return self._snapshot_locked()

    def pending_snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {wallet: dict(entry) for wallet, entry in self._pending.items()}

    def _snapshot_locked(self) -> dict[str, Any]:
        counters: dict[str, Any] = {
            key: (list(value) if isinstance(value, list) else value)
            for key, value in self._counters.items()
        }
        counters["failed"] = self._ordered(self._counters["failed"])
        counters["skipped_dates"] = sorted(set(self._counters["skipped_dates"]))
        return counters

    def _ordered(self, wallets: Iterable[str]) -> list[str]:
        members = set(wallets)
        ordered = [wallet for wallet in self._wallets if wallet in members]
        # A wallet can only be outside ``self._wallets`` through a malformed
        # checkpoint; keep it visible and deterministic rather than dropping it.
        ordered.extend(sorted(members - set(self._wallets)))
        return ordered

    def _save_locked(self) -> None:
        _atomic_write_json(
            self._checkpoint_path,
            _checkpoint_payload(
                wallets=self._wallets,
                dates=self._dates,
                completed=self._ordered(self._completed),
                pending=self._pending,
                counters=self._snapshot_locked(),
                scope_sha256=self._scope_sha256,
                activity_types=self._activity_types,
                include_deposits=self._include_deposits,
            ),
        )


# ---------------------------------------------------------------------------
# Fetch
# ---------------------------------------------------------------------------


def _fetch_activity(
    transport: Callable[[str, Mapping[str, Any]], dict[str, Any]],
    limiter: _RateLimiter,
    counters: "_Counters",
    wallet: str,
    *,
    cursor: str | None,
    on_page: Callable[[list[Mapping[str, Any]], str | None], None],
    page_size: int = ACTIVITY_LIMIT,
    activity_types: Sequence[str] = (),
    include_deposits: bool = False,
    backoff_sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Full history (``start=1``), oldest first, following ``next_cursor``.

    ``activity_types`` scopes the walk to the ledger-relevant event types; an
    empty sequence asks for the whole vocabulary, exactly as before the flag
    existed.  Deposits and withdrawals are excluded by the API unless
    ``include_deposits`` is set.
    """

    while True:
        params: dict[str, Any] = {
            "user": wallet,
            "limit": int(page_size),
            "start": 1,
            "sort_direction": "ASC",
        }
        if activity_types:
            params["type"] = ",".join(activity_types)
            # The filter names the types; the API's default gate still hides
            # deposits unless they were explicitly requested.
            params["exclude_deposits_withdrawals"] = (
                "false" if include_deposits else "true"
            )
        elif include_deposits:
            # Full vocabulary, but the default gate must be opened explicitly.
            params["exclude_deposits_withdrawals"] = "false"
        if cursor is not None:
            params["cursor"] = cursor
        payload = _request(
            transport,
            limiter,
            counters,
            ACTIVITY_PATH,
            params,
            backoff_sleep=backoff_sleep,
        )
        rows = _payload_rows(payload)
        counters.bump("activity_pages")
        cursor = _next_cursor(payload)
        on_page(rows, cursor)
        if cursor is None:
            return


def _fetch_snapshots(
    transport: Callable[[str, Mapping[str, Any]], dict[str, Any]],
    limiter: _RateLimiter,
    counters: "_Counters",
    wallet: str,
    dates: Sequence[str],
    *,
    start_index: int = 0,
    cursor: str | None = None,
    on_page: Callable[[str, list[Mapping[str, Any]], str | None], None],
    page_size: int = SNAPSHOT_LIMIT,
    backoff_sleep: Callable[[float], None] = time.sleep,
) -> None:
    """One request per ``(wallet, date)`` plus cursor pages."""

    for index in range(start_index, len(dates)):
        day = dates[index]
        page_cursor = cursor if index == start_index else None
        while True:
            params: dict[str, Any] = {
                "user": wallet,
                "date": day,
                "limit": int(page_size),
            }
            if page_cursor is not None:
                params["cursor"] = page_cursor
            try:
                payload = _request(
                    transport,
                    limiter,
                    counters,
                    SNAPSHOT_PATH,
                    params,
                    backoff_sleep=backoff_sleep,
                )
            except TransportError as exc:
                # ONLY a 400 skips a date: the snapshot route serves a rolling
                # window of closed days and answers 400 outside it. A 429 is
                # throttling, not a refusal -- treating it as a skip silently
                # dropped checkpoints, which corrupts the reconciliation far more
                # than a slow run does. Every other status is retried.
                if exc.status == 400:
                    counters.record_skipped(day)
                    break
                raise
            rows = _payload_rows(payload)
            counters.bump("snapshot_pages")
            page_cursor = _next_cursor(payload)
            on_page(day, rows, page_cursor)
            if page_cursor is None:
                break


# ---------------------------------------------------------------------------
# Deterministic files
# ---------------------------------------------------------------------------


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    temporary.write_bytes(payload)
    os.replace(temporary, path)


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    text = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    _atomic_write_bytes(path, text.encode("utf-8"))


def _atomic_write_parquet(path: Path, frame: pl.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    frame.write_parquet(temporary)
    os.replace(temporary, path)


def _pick(row: Mapping[str, Any], aliases: Sequence[str]) -> Any:
    for name in aliases:
        if name in row and row[name] is not None:
            return row[name]
    return None


def _coerce(value: Any, dtype: pl.DataType) -> Any:
    if value is None:
        return None
    if dtype == pl.Utf8:
        return str(value)
    if dtype == pl.Int64:
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, float):
            return int(round(value))
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    if dtype == pl.Float64:
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    raise TypeError(f"unsupported dtype: {dtype}")


def _canonical_frame(
    rows: Sequence[Mapping[str, Any]],
    columns: Sequence[str],
    aliases: Mapping[str, tuple[str, ...]],
    dtypes: Mapping[str, pl.DataType],
) -> pl.DataFrame:
    data: dict[str, list[Any]] = {column: [] for column in columns}
    for row in rows:
        for column in columns:
            data[column].append(_coerce(_pick(row, aliases[column]), dtypes[column]))
    return pl.DataFrame(data, schema={column: dtypes[column] for column in columns})


def _normalise_activity(rows: Sequence[Mapping[str, Any]]) -> pl.DataFrame:
    frame = _canonical_frame(rows, ACTIVITY_COLUMNS, _ACTIVITY_ALIASES, _ACTIVITY_DTYPES)
    return frame.unique(maintain_order=True).sort(
        ["wallet", "timestamp", "type", "transaction_hash", "token_id"],
        nulls_last=True,
    )


def _normalise_snapshots(rows: Sequence[Mapping[str, Any]]) -> pl.DataFrame:
    frame = _canonical_frame(rows, SNAPSHOT_COLUMNS, _SNAPSHOT_ALIASES, _SNAPSHOT_DTYPES)
    return frame.unique(maintain_order=True).sort(
        ["wallet", "date", "asset"], nulls_last=True
    )


def _file_record(path: Path, rows: int) -> dict[str, Any]:
    payload = path.read_bytes()
    return {"rows": int(rows), "bytes": len(payload), "sha256": hashlib.sha256(payload).hexdigest()}


def _wallet_digest(wallets: Sequence[str]) -> str:
    return hashlib.sha256("\n".join(wallets).encode("utf-8")).hexdigest()


def _scope_digest(
    wallets: Sequence[str],
    activity_types: Sequence[str],
    include_deposits: bool,
) -> str:
    """Run identity: the wallet list *and* the activity-type scope.

    A scoped checkpoint must never be resumed by a run that asks a different
    question, so the effective type list is part of the hash material, not just
    the wallet set.
    """

    material = "\n".join(
        [
            "\n".join(wallets),
            ",".join(activity_types),
            "include_deposits=1" if include_deposits else "include_deposits=0",
        ]
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _data_version(wallets_sha: str, dates: Sequence[str], activity_sha: str, snapshot_sha: str) -> str:
    material = "\n".join([wallets_sha, ",".join(sorted(dates)), activity_sha, snapshot_sha])
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------


def _plan_lines(wallets: Sequence[str], dates: Sequence[str], out_dir: Path) -> list[str]:
    activity_pages = len(wallets)
    snapshot_pages = len(wallets) * len(dates)
    lines = [
        f"wallets: {len(wallets)}",
        f"dates: {len(dates)}",
    ]
    lines.extend(f"date: {day}" for day in dates)
    lines.extend(
        [
            f"estimated_activity_pages: {activity_pages}",
            f"estimated_snapshot_pages: {snapshot_pages}",
            f"estimated_pages: {activity_pages + snapshot_pages}",
            f"out_dir: {_display_path(out_dir)}",
            "dry_run: true",
        ]
    )
    return lines


def _checkpoint_payload(
    *,
    wallets: Sequence[str],
    dates: Sequence[str],
    completed: Sequence[str],
    pending: Mapping[str, Mapping[str, Any]],
    counters: Mapping[str, Any],
    scope_sha256: str | None = None,
    activity_types: Sequence[str] = (),
    include_deposits: bool = False,
) -> dict[str, Any]:
    failed_set = {str(wallet) for wallet in counters.get("failed", [])}
    failed = [wallet for wallet in wallets if wallet in failed_set]
    failed.extend(sorted(failed_set - set(wallets)))
    default_types = tuple(sorted(ACTIVITY_TYPES))
    scope = scope_sha256 or _scope_digest(
        wallets, activity_types or default_types, include_deposits
    )
    return {
        "schema": CHECKPOINT_SCHEMA,
        # ``scope_sha256`` folds the activity-type scope into the run identity;
        # ``wallets_sha256`` stays as the alias older checkpoints and readers use.
        "scope_sha256": scope,
        "wallets_sha256": scope,
        "activity_types": list(activity_types),
        "include_deposits": bool(include_deposits),
        "dates": list(dates),
        "completed_wallets": list(completed),
        "pending": {
            str(wallet): {
                "phase": str(entry.get("phase") or "activity"),
                "date": entry.get("date"),
                "cursor": entry.get("cursor"),
            }
            for wallet, entry in dict(pending).items()
        },
        "requests": {
            "activity_pages": int(counters.get("activity_pages", 0)),
            "snapshot_pages": int(counters.get("snapshot_pages", 0)),
            "retries": int(counters.get("retries", 0)),
            "failed": failed,
            "skipped_dates": sorted(set(counters.get("skipped_dates", []))),
        },
    }


def _write_outputs(
    out_dir: Path,
    *,
    staging: Path,
    wallets: Sequence[str],
    dates: Sequence[str],
    membership: str | None,
    variant: str | None,
    max_wallets: int | None,
    rps: int,
    page_size: int,
    status: Mapping[str, Any],
    counters: Mapping[str, Any],
    pending: Mapping[str, Mapping[str, Any]],
    activity_types: Sequence[str] = (),
    type_filter: Sequence[str] = (),
    include_deposits: bool = False,
) -> dict[str, Any]:
    """Assemble the staging rows into the canonical parquet pair and manifest."""

    wallet_set = set(wallets)
    failed_set = {str(wallet) for wallet in counters.get("failed", [])}
    # Wallet order, never completion order: two runs of the same inputs must
    # byte-identically agree on the manifest and the checkpoint.
    ordered_failed = [wallet for wallet in wallets if wallet in failed_set]
    ordered_failed.extend(sorted(failed_set - wallet_set))
    completed = [wallet for wallet in wallets if wallet not in failed_set]
    activity_rows: list[dict[str, Any]] = []
    snapshot_rows: list[dict[str, Any]] = []
    if staging.exists():
        for path in sorted(staging.iterdir()):
            if not path.is_file() or not path.name.endswith(".jsonl"):
                continue
            is_activity = path.name.startswith("activity-")
            aliases = _ACTIVITY_ALIASES if is_activity else _SNAPSHOT_ALIASES
            for row in _read_jsonl(path):
                wallet = _pick(row, aliases["wallet"])
                if not isinstance(wallet, str) or wallet.lower() not in wallet_set:
                    continue
                if is_activity:
                    activity_rows.append(row)
                else:
                    snapshot_rows.append(row)

    activity = _normalise_activity(activity_rows)
    if type_filter:
        # The API is asked for exactly these types; filtering again keeps the
        # artifact honest if a server version ignores the parameter.
        allowed = [str(kind).upper() for kind in type_filter]
        activity = activity.filter(pl.col("type").str.to_uppercase().is_in(allowed))
    snapshots = _normalise_snapshots(snapshot_rows)

    out_dir.mkdir(parents=True, exist_ok=True)
    activity_path = out_dir / "activity.parquet"
    snapshot_path = out_dir / "snapshots.parquet"
    _atomic_write_parquet(activity_path, activity)
    _atomic_write_parquet(snapshot_path, snapshots)

    activity_file = _file_record(activity_path, activity.height)
    snapshot_file = _file_record(snapshot_path, snapshots.height)
    scope_sha = _scope_digest(wallets, activity_types, include_deposits)
    manifest = {
        "schema": FETCH_SCHEMA,
        "api": {"base": API_BASE, "status": dict(status)},
        "params": {
            "start": 1,
            "dates": list(dates),
            "rps": int(rps),
            "page_size": int(page_size),
            "membership": membership,
            "variant": variant,
            "max_wallets": max_wallets,
            "activity_types": list(activity_types),
            "include_deposits": bool(include_deposits),
        },
        "wallets": {"count": len(wallets), "sha256": scope_sha},
        "requests": {
            "activity_pages": int(counters.get("activity_pages", 0)),
            "snapshot_pages": int(counters.get("snapshot_pages", 0)),
            "retries": int(counters.get("retries", 0)),
            "failed": ordered_failed,
            "skipped_dates": sorted(set(counters.get("skipped_dates", []))),
        },
        "files": {
            "activity.parquet": activity_file,
            "snapshots.parquet": snapshot_file,
        },
        "fetched_at": _utc_now(),
        "data_version": _data_version(
            scope_sha, dates, activity_file["sha256"], snapshot_file["sha256"]
        ),
    }
    _atomic_write_json(out_dir / "manifest.json", manifest)
    _atomic_write_json(
        out_dir / "checkpoint.json",
        _checkpoint_payload(
            wallets=wallets,
            dates=dates,
            completed=completed,
            pending=pending,
            counters=counters,
            scope_sha256=scope_sha,
            activity_types=activity_types,
            include_deposits=include_deposits,
        ),
    )
    return manifest


def _resume_pending(previous: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Per-wallet resume state from a v2 checkpoint, or its legacy v1 ``current``.

    A v1 checkpoint names only the wallet that was in flight; that one entry is
    carried over verbatim so its cursor is never lost.  The sibling wallets it
    listed as failed had no stored position at all, so ``run`` seeds them at
    page 0 -- a v1 loss that cannot be recovered, only admitted.
    """

    pending: dict[str, dict[str, Any]] = {}
    stored = previous.get("pending")
    if isinstance(stored, Mapping):
        entries: Iterable[tuple[str, Any]] = stored.items()
    else:
        legacy = previous.get("current")
        if not isinstance(legacy, Mapping) or not isinstance(legacy.get("wallet"), str):
            return pending
        entries = [(str(legacy["wallet"]), legacy)]
    for wallet, entry in entries:
        if not isinstance(entry, Mapping):
            continue
        pending[str(wallet)] = {
            "phase": str(entry.get("phase") or "activity"),
            "date": entry.get("date"),
            "cursor": entry.get("cursor"),
        }
    return pending


def _process_wallet(
    wallet: str,
    *,
    state: _RunState,
    counters: _Counters,
    transport: Callable[[str, Mapping[str, Any]], dict[str, Any]],
    limiter: _RateLimiter,
    staging: Path,
    dates: Sequence[str],
    page_size: int,
    activity_types: Sequence[str] = (),
    include_deposits: bool = False,
    backoff_sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Fetch one wallet end to end: its activity walk then its snapshot dates.

    A wallet is the unit of parallelism: its own pages and dates run in order,
    so the per-wallet cursor semantics are exactly those of the sequential run.
    Every shared mutation goes through ``state``, which also serialises the
    checkpoint write behind each staged page.
    """

    if state.is_completed(wallet):
        state.clear_pending(wallet)
        return

    store = _Staging(staging, wallet)
    entry = state.pending_entry(wallet)
    if entry is None:
        # A wallet with no pending entry has nothing staged: start at page 1.
        store.reset()
        entry = {"phase": "activity", "date": None, "cursor": None}
        state.set_pending(wallet, entry)

    def activity_sink(rows: list[Mapping[str, Any]], next_cursor: str | None) -> None:
        store.append(store.activity, rows)
        state.set_pending(wallet, {"phase": "activity", "date": None, "cursor": next_cursor})

    def snapshot_sink(
        day: str, rows: list[Mapping[str, Any]], next_cursor: str | None
    ) -> None:
        tagged = []
        for row in rows:
            record = dict(row)
            record.setdefault("date", day)
            # Snapshot rows carry no wallet of their own: the address is the
            # request anchor, so it is stamped here or every row is dropped
            # when the staging files are assembled.
            record.setdefault("wallet", wallet)
            tagged.append(record)
        store.append(store.snapshots, tagged)
        # A finished date moves the entry to the *next* date: the resumed run
        # must not ask again for pages it already staged on this one.
        following: str | None = None
        if next_cursor is None:
            position = dates.index(day) + 1
            if position < len(dates):
                following = dates[position]
        if following is not None:
            state.set_pending(
                wallet, {"phase": "snapshots", "date": following, "cursor": None}
            )
        else:
            state.set_pending(
                wallet, {"phase": "snapshots", "date": day, "cursor": next_cursor}
            )

    phase = str(entry.get("phase") or "activity")
    activity_cursor: str | None = None
    snapshot_index = 0
    snapshot_cursor: str | None = None
    if phase == "activity":
        activity_cursor = entry.get("cursor")
    else:
        stored_date = entry.get("date")
        snapshot_cursor = entry.get("cursor")
        if stored_date in dates:
            snapshot_index = dates.index(stored_date)
        else:
            snapshot_index = 0
            snapshot_cursor = None

    try:
        if phase == "activity":
            _fetch_activity(
                transport,
                limiter,
                counters,
                wallet,
                cursor=activity_cursor,
                on_page=activity_sink,
                page_size=page_size,
                activity_types=activity_types,
                include_deposits=include_deposits,
                backoff_sleep=backoff_sleep,
            )
            # Activity is finished: advance the entry before the first
            # snapshot request, so a failure on that boundary resumes at the
            # snapshots instead of replaying every activity page.
            if dates:
                state.set_pending(
                    wallet, {"phase": "snapshots", "date": dates[0], "cursor": None}
                )
        _fetch_snapshots(
            transport,
            limiter,
            counters,
            wallet,
            dates,
            start_index=snapshot_index,
            cursor=snapshot_cursor,
            on_page=snapshot_sink,
            page_size=page_size,
            backoff_sleep=backoff_sleep,
        )
    except TransportError:
        # Keep the staged pages and the cursor: a page is only appended after
        # it was received in full, so a resume continues mid-wallet instead
        # of re-downloading a wallet that may already hold a million rows.
        # The pending entry stays put, cursor pointing at the page that
        # failed, so the next --resume retries exactly that page.  The other
        # workers are untouched: this exception never leaves the worker.
        state.record_failure(wallet)
        return

    state.complete(wallet)


def run(
    args: argparse.Namespace,
    *,
    transport: Callable[[str, Mapping[str, Any]], dict[str, Any]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    out_dir = Path(args.out_dir)
    membership_path = Path(args.membership) if args.membership else None
    wallets_path = Path(args.wallets) if args.wallets else None
    wallets = _load_wallets(
        membership=membership_path,
        variant=args.variant,
        wallets_path=wallets_path,
        preserve_order=bool(getattr(args, "preserve_order", False)),
    )
    if args.max_wallets is not None:
        wallets = wallets[: args.max_wallets]
    dates = _parse_dates(args.dates)
    activity_types, type_filter, include_deposits = _resolve_activity_scope(args)

    if args.dry_run:
        for line in _plan_lines(wallets, dates, out_dir):
            print(line)
        return 0

    limiter = _RateLimiter(args.rps, sleep=sleep, clock=clock)
    workers = int(getattr(args, "workers", DEFAULT_WORKERS))
    transport = transport if transport is not None else _default_transport()
    staging = out_dir / ".staging"

    counters: dict[str, Any] = {
        "activity_pages": 0,
        "snapshot_pages": 0,
        "retries": 0,
        "failed": [],
    }
    completed: list[str] = []
    #: One entry per unfinished wallet: ``{phase, date, cursor}``.  Every page
    #: advances the entry, so a resume continues from the exact page that failed
    #: for *each* wallet instead of restarting the last one in flight.
    pending: dict[str, dict[str, Any]] = {}
    scope_sha = _scope_digest(wallets, activity_types, include_deposits)

    checkpoint_path = out_dir / "checkpoint.json"
    resume = False
    if args.resume and checkpoint_path.exists():
        try:
            previous = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            previous = {}
        if isinstance(previous, Mapping):
            # A checkpoint written before the scope existed carries only the
            # wallet hash; it may be resumed only by a run that asks the same
            # full-vocabulary question.
            stored_scope = previous.get("scope_sha256")
            if stored_scope is not None:
                scope_matches = stored_scope == scope_sha
            else:
                scope_matches = (
                    not type_filter
                    and not include_deposits
                    and previous.get("wallets_sha256") == _wallet_digest(wallets)
                )
        else:
            scope_matches = False
        if (
            isinstance(previous, Mapping)
            and scope_matches
            and list(previous.get("dates") or []) == list(dates)
        ):
            resume = True
            completed = [str(w) for w in previous.get("completed_wallets") or []]
            pending = _resume_pending(previous)
            for wallet in completed:
                pending.pop(wallet, None)
            resumed_requests = previous.get("requests")
            if isinstance(resumed_requests, Mapping):
                counters["activity_pages"] = int(resumed_requests.get("activity_pages") or 0)
                counters["snapshot_pages"] = int(resumed_requests.get("snapshot_pages") or 0)
                counters["retries"] = int(resumed_requests.get("retries") or 0)
                counters["failed"] = [str(w) for w in resumed_requests.get("failed") or []]
            if "pending" not in previous:
                # v1 kept a single ``current`` slot: any *other* wallet it listed
                # as failed lost its cursor when the slot moved on, and that loss
                # is unavoidable -- the position was never written.  Seed those
                # wallets explicitly at page 0; the wallet loop resets their
                # staging so the restarted pages cannot duplicate rows.
                for wallet in counters["failed"]:
                    if wallet not in pending and wallet in wallets:
                        pending[wallet] = {"phase": "activity", "date": None, "cursor": None}
    if not resume:
        completed = []
        pending = {}
        if staging.exists():
            for path in staging.iterdir():
                if path.is_file():
                    path.unlink()
        counters["failed"] = []

    state = _RunState(
        checkpoint_path=checkpoint_path,
        wallets=wallets,
        dates=dates,
        completed=completed,
        pending=pending,
        counters=counters,
        scope_sha256=scope_sha,
        activity_types=activity_types,
        include_deposits=include_deposits,
    )
    counters_view = state.counters_view()

    # The status block is advisory metadata; fetch it once before the wallet loop.
    status_payload = _request(
        transport, limiter, counters_view, STATUS_PATH, {}, backoff_sleep=sleep
    )
    status = status_payload.get("data")
    if not isinstance(status, Mapping):
        status = {}

    state.save()

    page_size = int(args.page_size)

    def process(wallet: str) -> None:
        _process_wallet(
            wallet,
            state=state,
            counters=counters_view,
            transport=transport,
            limiter=limiter,
            staging=staging,
            dates=dates,
            page_size=page_size,
            activity_types=type_filter,
            include_deposits=include_deposits,
            backoff_sleep=sleep,
        )

    # The pool is the only difference between a sequential and a parallel run:
    # ``--workers 1`` is this same worker function with a single thread, so a
    # wallet's pages and dates always stay in order inside its own worker.
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for _ in pool.map(process, wallets):
            pass

    # Wallet order, never completion order: it is what the artifact writers see.
    counters = state.counters_snapshot()
    pending = state.pending_snapshot()
    failed = list(counters["failed"])

    manifest = _write_outputs(
        out_dir,
        staging=staging,
        wallets=wallets,
        dates=dates,
        membership=_display_path(membership_path) if membership_path else None,
        variant=args.variant,
        max_wallets=args.max_wallets,
        rps=args.rps,
        page_size=page_size,
        status=status,
        counters=counters,
        pending=pending,
        activity_types=activity_types,
        type_filter=type_filter,
        include_deposits=include_deposits,
    )
    if not failed and not pending and staging.exists():
        for path in staging.iterdir():
            if path.is_file():
                path.unlink()
        try:
            staging.rmdir()
        except OSError:
            pass
    _ = manifest
    if (failed or pending) and not args.allow_partial:
        return 1
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="fetch_wallet_inventory.py",
        description="Fetch Polymarket wallet activity and snapshot checkpoints.",
    )
    parser.add_argument("--membership", default=None, help="membership JSON (variant -> months -> wallets)")
    parser.add_argument("--variant", default=None, help="one membership variant (default: all)")
    parser.add_argument("--wallets", default=None, help="JSON file holding a list of 0x wallets")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="output directory")
    parser.add_argument("--dates", default=None, help="comma-separated YYYY-MM-DD snapshot dates")
    parser.add_argument("--max-wallets", type=int, default=None, help="cap the wallet set")
    parser.add_argument("--rps", type=int, default=DEFAULT_RPS, help="requests per second (1..20)")
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"concurrent wallet workers sharing one rate limit ({MIN_WORKERS}..{MAX_WORKERS})",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=DEFAULT_PAGE_SIZE,
        help=f"rows per activity/snapshot page ({MIN_PAGE_SIZE}..{MAX_PAGE_SIZE})",
    )
    parser.add_argument("--resume", action="store_true", help="continue from checkpoint.json")
    parser.add_argument("--dry-run", action="store_true", help="print the plan and exit")
    parser.add_argument(
        "--preserve-order",
        action="store_true",
        help="keep the --wallets file order instead of sorting (cheap wallets first)",
    )
    parser.add_argument(
        "--activity-types",
        default=None,
        help="comma-separated activity types to fetch (default: every type)",
    )
    parser.add_argument(
        "--exclude-trades",
        action="store_true",
        help="fetch every activity type except TRADE (the tape already holds trades)",
    )
    parser.add_argument(
        "--include-deposits",
        action="store_true",
        help="ask the API to include DEPOSIT and WITHDRAWAL rows",
    )
    parser.add_argument("--allow-partial", action="store_true", help="exit 0 when a wallet failed")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    transport: Callable[[str, Mapping[str, Any]], dict[str, Any]] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if not MIN_RPS <= args.rps <= MAX_RPS:
        print(f"error: --rps must be between {MIN_RPS} and {MAX_RPS}", file=sys.stderr)
        return 2
    if not MIN_WORKERS <= args.workers <= MAX_WORKERS:
        print(
            f"error: --workers must be between {MIN_WORKERS} and {MAX_WORKERS}",
            file=sys.stderr,
        )
        return 2
    if not MIN_PAGE_SIZE <= args.page_size <= MAX_PAGE_SIZE:
        print(
            f"error: --page-size must be between {MIN_PAGE_SIZE} and {MAX_PAGE_SIZE}",
            file=sys.stderr,
        )
        return 2
    if args.max_wallets is not None and args.max_wallets < 1:
        print("error: --max-wallets must be >= 1", file=sys.stderr)
        return 2
    try:
        return run(args, transport=transport, sleep=sleep, clock=clock)
    except UsageError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except TransportError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # interrupted mid-wallet: checkpoint is already saved
        print(f"error: interrupted: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
