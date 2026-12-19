"""Polymarket trade clock for edge2: maps each on-chain transaction to the API's own timestamp.

The derived tape's timestamps drift from Polymarket's clock (0..~17 h in 2024-10..2025-10),
while prices match exactly by transaction hash. This module fetches the public trade history
per condition, keeps only the columns needed to join by transaction, and builds one
``tx_fingerprint -> api_ts`` table.

Artifacts (all under ``out_dir``, normally ``var/external/polymarket_clock``):

- ``trades/<condition_id>.parquet``: columns ``condition_id, transaction_hash, api_ts, price,
  size, side, outcome_index``. Profile fields (wallet, name, pseudonym, bio, images) are never
  written.
- ``trades/<condition_id>.done.json``: written after the parquet; its presence marks the
  condition complete. Conditions without it are not used by :func:`build_clock`.
- ``conditions.json``: the condition list a fetch run asked for (lets the build report missing ones).
- ``clock.parquet``: ``tx_fingerprint UInt64, api_ts Int64, n_api_rows Int64, conflict Boolean``,
  one row per transaction fingerprint.
- ``manifest.json``: counts, missing conditions and the sha256 of ``clock.parquet``.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

import polars as pl

from backend.data.challenge.edge2.common import check_months
from backend.data.factors.tape import _fingerprint_expr

API_URL = "https://data-api.polymarket.com/v2/trades"
USER_AGENT = "research-client/1.0"
TIMEOUT_S = 30.0
PAGE_LIMIT = 500
MANIFEST_SCHEMA = "edge2_polymarket_clock_v1"
CONDITIONS_FILE = "conditions.json"
CLOCK_FILE = "clock.parquet"
MANIFEST_FILE = "manifest.json"

TRADE_SCHEMA: dict[str, pl.DataType] = {
    "condition_id": pl.Utf8,
    "transaction_hash": pl.Utf8,
    "api_ts": pl.Int64,
    "price": pl.Float64,
    "size": pl.Float64,
    "side": pl.Utf8,
    "outcome_index": pl.Int64,
}
CLOCK_SCHEMA: dict[str, pl.DataType] = {
    "tx_fingerprint": pl.UInt64,
    "api_ts": pl.Int64,
    "n_api_rows": pl.Int64,
    "conflict": pl.Boolean,
}

_CONDITION_RE = re.compile(r"^0x[0-9a-fA-F]{64}$")
_MATCH_MONTH_RE = re.compile(r"(\d{4}-\d{2})-\d{2}$")


class ClockApiError(RuntimeError):
    """A failed API call. ``status`` is the HTTP code, or None for a transport/parse failure."""

    def __init__(self, status: int | None, message: str) -> None:
        super().__init__(message)
        self.status = status


def _retryable(status: int | None) -> bool:
    return status is None or status == 429 or status >= 500


def _http_get_json(url: str) -> dict[str, Any]:
    """Default fetcher: one GET with a generic User-Agent and a 30 s timeout."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:  # before OSError: HTTPError subclasses URLError
        raise ClockApiError(exc.code, f"HTTP {exc.code} for trades request") from exc
    except OSError as exc:  # URLError, timeouts, connection resets
        raise ClockApiError(None, f"transport error: {exc}") from exc
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ClockApiError(None, "response body is not JSON") from exc
    if not isinstance(data, dict):
        raise ClockApiError(None, "response body is not a JSON object")
    return data


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _write_parquet_atomic(df: pl.DataFrame, path: Path) -> None:
    tmp = path.with_name(path.name + ".tmp")
    df.write_parquet(tmp)
    os.replace(tmp, path)


def _write_json_atomic(obj: Any, path: Path) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _to_epoch(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and math.isfinite(v):
        return int(v)
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    return None


def _to_float(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and math.isfinite(float(v)):
        return float(v)
    if isinstance(v, str):
        try:
            x = float(v)
        except ValueError:
            return None
        return x if math.isfinite(x) else None
    return None


def _to_int(v: Any) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, str) and v.strip().isdigit():
        return int(v.strip())
    return None


def _to_str(v: Any) -> str | None:
    return v if isinstance(v, str) else None


def conditions_for(tape_path: str | os.PathLike[str], months: Iterable[str]) -> list[str]:
    """Condition ids whose kickoff month (or, without a kickoff, the match_key date) is in ``months``.

    Only ``condition_id``, ``match_key`` and ``actual_kickoff_utc`` are read from the tape.
    """
    wanted = set(check_months(months))
    grouped = (
        pl.scan_parquet(str(tape_path))
        .filter(pl.col("condition_id").is_not_null())
        .group_by("condition_id")
        .agg(
            pl.col("actual_kickoff_utc").drop_nulls().first().alias("kickoff"),
            pl.col("match_key").drop_nulls().first().alias("match_key"),
        )
        .collect()
    )
    out: set[str] = set()
    for cid, kickoff, match_key in grouped.iter_rows():
        if kickoff is not None:
            month = kickoff.astimezone(timezone.utc).strftime("%Y-%m")
        else:
            m = _MATCH_MONTH_RE.search(match_key or "")
            if m is None:
                continue
            month = m.group(1)
        if month in wanted:
            out.add(cid)
    return sorted(out)


def _page_rows(cid: str, rows: list[dict[str, Any]]) -> pl.DataFrame:
    """Keep the trade fields only; any profile/wallet field in ``rows`` is dropped here."""
    records = [
        {
            "condition_id": cid,
            "transaction_hash": _to_str(r.get("transaction_hash")),
            "api_ts": _to_epoch(r.get("timestamp")),
            "price": _to_float(r.get("price")),
            "size": _to_float(r.get("size")),
            "side": _to_str(r.get("side")),
            "outcome_index": _to_int(r.get("outcome_index")),
        }
        for r in rows
        if isinstance(r, dict)
    ]
    return pl.DataFrame(records, schema=TRADE_SCHEMA, strict=False)


def fetch_condition(
    cid: str,
    out_dir: str | os.PathLike[str],
    *,
    fetcher: Callable[[str], dict[str, Any]] | None = None,
    sleep: Callable[[float], Any] = time.sleep,
    pause_s: float = 0.5,
    max_retries: int = 4,
) -> dict[str, Any]:
    """Fetch the full cursor-paged trade history of one condition into ``trades/<cid>.parquet``.

    Skips when the done marker exists. Retries 429, 5xx and transport failures with exponential
    backoff (``pause_s * 2**attempt``). A failure after the retries raises and leaves no marker.
    Returns the done-marker content plus ``skipped``.
    """
    if not _CONDITION_RE.match(cid):
        raise ValueError(f"edge2 clock: condition id must be 0x + 64 hex, got {cid!r}")
    trades_dir = Path(out_dir) / "trades"
    parquet_path = trades_dir / f"{cid}.parquet"
    marker_path = trades_dir / f"{cid}.done.json"
    if marker_path.is_file() and parquet_path.is_file():
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        return {**marker, "skipped": True}

    get = fetcher if fetcher is not None else _http_get_json
    rows: list[dict[str, Any]] = []
    pages = 0
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        params: dict[str, Any] = {"condition": cid, "limit": PAGE_LIMIT}
        if cursor is not None:
            params["cursor"] = cursor
        url = f"{API_URL}?{urllib.parse.urlencode(params)}"
        payload = _get_with_retry(get, url, sleep=sleep, pause_s=pause_s, max_retries=max_retries)
        data = payload.get("data")
        if not isinstance(data, list):
            raise ClockApiError(None, f"condition {cid}: page {pages + 1} has no data list")
        rows.extend(r for r in data if isinstance(r, dict))
        pages += 1
        pagination = payload.get("pagination") or {}
        if not pagination.get("has_more"):
            break
        nxt = pagination.get("next_cursor")
        if not isinstance(nxt, str) or not nxt:
            raise RuntimeError(f"edge2 clock: condition {cid}: has_more without next_cursor")
        if nxt in seen_cursors:
            raise RuntimeError(f"edge2 clock: condition {cid}: cursor did not advance")
        seen_cursors.add(nxt)
        cursor = nxt
        sleep(pause_s)

    trades_dir.mkdir(parents=True, exist_ok=True)
    df = _page_rows(cid, rows)
    _write_parquet_atomic(df, parquet_path)
    marker = {"condition_id": cid, "pages": pages, "rows": df.height, "finished_at": _utc_now_iso()}
    _write_json_atomic(marker, marker_path)
    return {**marker, "skipped": False}


def _get_with_retry(
    get: Callable[[str], dict[str, Any]],
    url: str,
    *,
    sleep: Callable[[float], Any],
    pause_s: float,
    max_retries: int,
) -> dict[str, Any]:
    attempt = 0
    while True:
        try:
            return get(url)
        except ClockApiError as exc:
            if not _retryable(exc.status) or attempt >= max_retries:
                raise
            sleep(pause_s * (2**attempt))
            attempt += 1


def build_clock(out_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """Join all completed trade files into ``clock.parquet`` and write ``manifest.json``.

    Only conditions with a done marker are used. Rows with a null transaction fingerprint or a
    null timestamp are dropped and counted. ``api_ts`` is the minimum timestamp of a transaction's
    API rows; ``conflict`` is true when those rows disagree.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    trades_dir = out / "trades"
    parquets = sorted(trades_dir.glob("*.parquet")) if trades_dir.is_dir() else []
    usable = [p for p in parquets if (trades_dir / f"{p.stem}.done.json").is_file()]
    incomplete = sorted(p.stem for p in parquets if p not in usable)

    expected: list[str] | None = None
    conditions_file = out / CONDITIONS_FILE
    if conditions_file.is_file():
        expected = list(json.loads(conditions_file.read_text(encoding="utf-8"))["conditions"])
    done_ids = sorted(p.stem for p in usable)
    if expected is not None:
        missing = sorted(set(expected) - set(done_ids))
    else:
        missing = sorted(set(incomplete))

    clock_path = out / CLOCK_FILE
    if usable:
        base = (
            pl.scan_parquet([str(p) for p in usable])
            .select("transaction_hash", "api_ts")
            .with_columns(_fingerprint_expr("transaction_hash"))
        )
        counts = base.select(
            pl.len().alias("raw_rows"),
            pl.col("tx_fingerprint").is_null().sum().alias("null_fingerprint_rows"),
            (pl.col("tx_fingerprint").is_not_null() & pl.col("api_ts").is_null())
            .sum()
            .alias("null_ts_rows"),
        ).collect()
        clock = (
            base.filter(pl.col("tx_fingerprint").is_not_null() & pl.col("api_ts").is_not_null())
            .group_by("tx_fingerprint")
            .agg(
                pl.col("api_ts").min().alias("api_ts"),
                pl.len().alias("n_api_rows"),
                (pl.col("api_ts").n_unique() > 1).alias("conflict"),
            )
            .sort("tx_fingerprint")
            .collect()
            .cast(CLOCK_SCHEMA)
        )
        raw_rows = int(counts["raw_rows"][0])
        null_fp = int(counts["null_fingerprint_rows"][0])
        null_ts = int(counts["null_ts_rows"][0])
    else:
        clock = pl.DataFrame(schema=CLOCK_SCHEMA)
        raw_rows = null_fp = null_ts = 0

    _write_parquet_atomic(clock, clock_path)
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "source": API_URL,
        "clock_file": CLOCK_FILE,
        "clock_sha256": _sha256(clock_path),
        "clock_rows": clock.height,
        "conflicts": int(clock["conflict"].sum()) if clock.height else 0,
        "trade_rows_raw": raw_rows,
        "null_fingerprint_rows": null_fp,
        "null_api_ts_rows": null_ts,
        "conditions_done": len(done_ids),
        "conditions_expected": None if expected is None else len(expected),
        "conditions_missing": missing,
        "conditions_incomplete": incomplete,
    }
    _write_json_atomic(manifest, out / MANIFEST_FILE)
    return manifest
