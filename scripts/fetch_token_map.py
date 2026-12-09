#!/usr/bin/env python3
"""Fetch the ``(condition, outcome) -> ERC-1155 token id`` map for the tape.

The football tape names an outcome by ``token_symbol`` (``YES`` / ``NO``) and
carries no token id.  The on-chain activity feed and the position snapshots
speak in decimal ERC-1155 token ids.  Polymarket's Data API v2 ``/v2/tokens``
endpoint is the bridge: for a batch of condition ids it returns each outcome's
``token_id``, ``condition_id``, ``outcome_index``, ``outcome`` and ``neg_risk``.

The fetch is cursor-free (the endpoint takes a comma-separated batch of at most
ten conditions), resumable, rate limited, and deterministic.  Tests inject the
transport, so nothing here opens a socket under pytest.

Usage:
    uv run python scripts/fetch_token_map.py --conditions var/onchain/conditions.json
    uv run python scripts/fetch_token_map.py --conditions 0xabc...,0xdef...
    uv run python scripts/fetch_token_map.py --conditions conditions.csv --resume

Research only: no orders, no venue credentials, no profitability claim.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib import error as urlerror
from urllib import parse as urlparse
from urllib import request as urlrequest

import polars as pl

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.data.copy_trade.onchain import (  # noqa: E402
    TOKEN_MAP_COLUMNS,
    TOKEN_MAP_DTYPES,
    TOKEN_MAP_SCHEMA,
)

__all__ = [
    "API_BASE",
    "DEFAULT_OUT",
    "DEFAULT_RPS",
    "MAX_CONDITIONS_PER_CALL",
    "TOKEN_MAP_SCHEMA",
    "TransportError",
    "main",
    "run",
]

ROOT = Path(__file__).resolve().parents[1]

API_BASE = "https://data-api.polymarket.com/v2"
TOKEN_PATH = "/tokens"
#: The endpoint rejects a batch larger than ten conditions.
MAX_CONDITIONS_PER_CALL = 10
MIN_RPS = 1
MAX_RPS = 20
DEFAULT_RPS = 8
DEFAULT_OUT = ROOT / "var" / "onchain" / "token_map.parquet"
REQUEST_TIMEOUT_S = 60.0
#: The edge answers 403 to the default urllib agent; name the tool instead.
USER_AGENT = "hermit-research/1.0 (local personal research; data-api v2)"
SCRIPT = "fetch_token_map"


class TokenMapError(Exception):
    """A user-facing input error; ``main`` reports it on one stderr line."""


class TransportError(TokenMapError):
    """A transport failure carrying the HTTP status when there was one."""

    def __init__(self, status: int | None, message: str) -> None:
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Transport
# ---------------------------------------------------------------------------


def _default_transport(
    base: str = API_BASE,
) -> Callable[[str, Mapping[str, Any]], Any]:
    """``urllib`` transport; the only place in this module that opens a socket."""

    def transport(path: str, params: Mapping[str, Any]) -> Any:
        query = urlparse.urlencode(dict(params), doseq=True)
        request = urlrequest.Request(
            f"{base}{path}?{query}",
            headers={"accept": "application/json", "user-agent": USER_AGENT},
        )
        try:
            with urlrequest.urlopen(request, timeout=REQUEST_TIMEOUT_S) as response:
                return json.loads(response.read().decode("utf-8"))
        except urlerror.HTTPError as error:
            raise TransportError(
                error.code, f"HTTP {error.code} for {path}"
            ) from error
        except urlerror.URLError as error:
            raise TransportError(
                None, f"transport error for {path}: {error.reason}"
            ) from error

    return transport


# ---------------------------------------------------------------------------
# Input
# ---------------------------------------------------------------------------


def _text(value: Any) -> str:
    if value is None:
        return ""
    return str(value)


def _read_conditions_source(raw: str) -> str:
    """Read a path, or accept an inline JSON list / CSV of condition ids."""

    if not raw or not raw.strip():
        raise TokenMapError("conditions input is empty")
    candidate = Path(raw)
    try:
        exists = candidate.is_file()
    except OSError:
        exists = False
    if exists:
        try:
            return candidate.read_text(encoding="utf-8")
        except OSError as error:
            raise TokenMapError(f"cannot read conditions file {candidate}: {error}") from error
    stripped = raw.lstrip()
    if "," in raw or "\n" in raw or stripped.startswith("[") or stripped.lower().startswith("0x"):
        return raw
    raise TokenMapError(f"conditions input not found: {raw}")


def _parse_conditions(raw: str) -> list[str]:
    text = _read_conditions_source(raw)
    stripped = text.lstrip()
    if stripped.startswith("["):
        try:
            payload = json.loads(stripped)
        except ValueError as error:
            raise TokenMapError(f"conditions JSON is malformed: {error}") from error
        if not isinstance(payload, list):
            raise TokenMapError("conditions JSON must be a list of strings")
        values = payload
    else:
        values = [part for part in re.split(r"[,\s]+", text) if part]

    conditions: list[str] = []
    seen: set[str] = set()
    for value in values:
        if not isinstance(value, str):
            raise TokenMapError(f"condition id must be a string, got {type(value).__name__}")
        condition = value.strip().lower()
        if not condition or condition in seen:
            continue
        seen.add(condition)
        conditions.append(condition)
    if not conditions:
        raise TokenMapError("conditions input contains no condition ids")
    return conditions


# ---------------------------------------------------------------------------
# Output frame
# ---------------------------------------------------------------------------


def _empty_frame() -> pl.DataFrame:
    return pl.DataFrame(schema=TOKEN_MAP_DTYPES)


def _records(payload: Any) -> list[Mapping[str, Any]]:
    if isinstance(payload, list):
        rows: Any = payload
    elif isinstance(payload, Mapping):
        rows = None
        for key in ("data", "tokens", "results"):
            if isinstance(payload.get(key), list):
                rows = payload[key]
                break
        if rows is None:
            raise TokenMapError("token response has no data list")
    else:
        raise TokenMapError(
            f"token response must be a list or object, got {type(payload).__name__}"
        )
    for position, row in enumerate(rows):
        if not isinstance(row, Mapping):
            raise TokenMapError(f"token row[{position}] is not an object")
    return rows


def _token_record(row: Mapping[str, Any]) -> dict[str, Any] | None:
    condition = _text(row.get("condition_id")).strip().lower()
    token_id = _text(row.get("token_id")).strip()
    if not condition or not token_id:
        return None
    outcome_index = row.get("outcome_index")
    if outcome_index is not None:
        try:
            outcome_index = int(outcome_index)
        except (TypeError, ValueError):
            outcome_index = None
    neg_risk = row.get("neg_risk")
    if isinstance(neg_risk, str):
        neg_risk = {"true": True, "false": False}.get(neg_risk.strip().lower())
    elif neg_risk is not None and not isinstance(neg_risk, bool):
        neg_risk = bool(neg_risk)
    return {
        "condition_id": condition,
        "token_id": token_id,
        "outcome_index": outcome_index,
        "outcome": _text(row.get("outcome")),
        "neg_risk": neg_risk,
    }


def _canonical(frame: pl.DataFrame) -> pl.DataFrame:
    if frame.height == 0:
        return _empty_frame()
    return frame.select(TOKEN_MAP_COLUMNS).cast(TOKEN_MAP_DTYPES)


def _sorted_unique(frame: pl.DataFrame) -> pl.DataFrame:
    canonical = _canonical(frame)
    if canonical.height == 0:
        return canonical
    return canonical.sort(
        ["condition_id", "outcome_index", "token_id"], nulls_last=True
    ).unique(subset=list(TOKEN_MAP_COLUMNS), keep="first", maintain_order=True)


def _read_existing(path: Path) -> pl.DataFrame:
    if not path.is_file():
        return _empty_frame()
    try:
        frame = pl.read_parquet(path)
    except (OSError, pl.exceptions.PolarsError) as error:
        raise TokenMapError(f"cannot read token map {path}: {error}") from error
    missing = [column for column in TOKEN_MAP_COLUMNS if column not in frame.columns]
    if missing:
        raise TokenMapError(
            f"token map {path} is missing column(s): {', '.join(missing)}"
        )
    return _canonical(frame)


def _atomic_write_parquet(path: Path, frame: pl.DataFrame) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        frame.write_parquet(temporary, metadata={"schema": TOKEN_MAP_SCHEMA})
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------


def run(
    args: argparse.Namespace,
    *,
    transport: Callable[[str, Mapping[str, Any]], Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Fetch every condition not already in the output; write the map."""

    if not MIN_RPS <= int(args.rps) <= MAX_RPS:
        raise TokenMapError(
            f"--rps must be between {MIN_RPS} and {MAX_RPS}, got {args.rps}"
        )
    conditions = _parse_conditions(args.conditions)

    existing = _read_existing(args.out) if args.resume else _empty_frame()
    already = set(existing["condition_id"].drop_nulls().to_list())
    pending = [condition for condition in conditions if condition not in already]

    transport = transport if transport is not None else _default_transport()
    batches = [
        pending[index : index + MAX_CONDITIONS_PER_CALL]
        for index in range(0, len(pending), MAX_CONDITIONS_PER_CALL)
    ]

    collected: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for position, batch in enumerate(batches):
        if position:
            sleep(1.0 / float(args.rps))
        try:
            payload = transport(TOKEN_PATH, {"condition": ",".join(batch)})
        except TransportError as error:
            failed.append(
                {
                    "conditions": list(batch),
                    "status": error.status,
                    "error": str(error),
                }
            )
            continue
        for row in _records(payload):
            record = _token_record(row)
            if record is not None:
                collected.append(record)

    new = _canonical(
        pl.DataFrame(collected, schema_overrides=TOKEN_MAP_DTYPES)
        if collected
        else _empty_frame()
    )
    frame = _sorted_unique(pl.concat([existing, new], how="vertical_relaxed"))
    _atomic_write_parquet(args.out, frame)
    return {
        "rows": int(frame.height),
        "conditions": len(conditions),
        "skipped": len(conditions) - len(pending),
        "batches": len(batches),
        "failed": failed,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--conditions",
        type=str,
        default=None,
        help="path to a JSON list / CSV of condition ids, or an inline CSV",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--rps", type=int, default=DEFAULT_RPS)
    parser.add_argument("--resume", action="store_true")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    transport: Callable[[str, Mapping[str, Any]], Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    args = build_parser().parse_args(argv)
    if not args.conditions:
        print(f"{SCRIPT}: --conditions is required", file=sys.stderr)
        return 2
    try:
        result = run(args, transport=transport, sleep=sleep)
    except (TokenMapError, ValueError, KeyError, OSError, pl.exceptions.PolarsError) as error:
        print(f"{SCRIPT}: {error}", file=sys.stderr)
        return 2
    print(
        f"{SCRIPT}: rows={result['rows']} batches={result['batches']} "
        f"failed={len(result['failed'])}"
    )
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
