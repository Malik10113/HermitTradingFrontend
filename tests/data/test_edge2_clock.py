"""edge2 Polymarket clock: offline tests with an injected fetcher and synthetic frames."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import polars as pl
import pytest

from backend.data.challenge.edge2 import clock
from backend.data.factors.tape import _fingerprint_expr

CID = "0x" + "ab" * 32
CID2 = "0x" + "cd" * 32
PROFILE_FIELDS = ("proxy_wallet", "name", "pseudonym", "bio", "profile_image")
TRADE_COLUMNS = ["condition_id", "transaction_hash", "api_ts", "price", "size", "side", "outcome_index"]


def _hash(n: int) -> str:
    """Distinct top-64-bit fingerprint per ``n`` (the join key is the first 16 hex digits)."""
    return "0x" + f"{n:016x}" + "0" * 48


def _row(h: str, ts: int, **extra) -> dict:
    row = {
        "transaction_hash": h,
        "timestamp": ts,
        "price": 0.42,
        "size": 10.0,
        "side": "BUY",
        "outcome_index": 0,
        "proxy_wallet": "0x" + "11" * 20,
        "name": "Alice Example",
        "pseudonym": "Quiet Otter",
        "bio": "private bio text",
        "profile_image": "https://example.invalid/p.jpg",
    }
    row.update(extra)
    return row


class FakeApi:
    """Serves ``pages`` in order; each entry is a payload dict or an exception to raise."""

    def __init__(self, pages: list) -> None:
        self.pages = list(pages)
        self.urls: list[str] = []

    def __call__(self, url: str) -> dict:
        self.urls.append(url)
        item = self.pages.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _page(rows, *, next_cursor=None) -> dict:
    return {
        "data": rows,
        "pagination": {"limit": 500, "offset": 0, "has_more": next_cursor is not None,
                       "next_cursor": next_cursor or ""},
    }


def _no_sleep(_s: float) -> None:
    return None


def test_module_imports() -> None:
    assert clock.PAGE_LIMIT == 500
    assert clock.USER_AGENT == "research-client/1.0"
    assert callable(clock.conditions_for) and callable(clock.fetch_condition) and callable(clock.build_clock)


def test_cursor_paging_over_three_pages(tmp_path: Path) -> None:
    api = FakeApi([
        _page([_row(_hash(1), 100)], next_cursor="c1"),
        _page([_row(_hash(2), 200)], next_cursor="c2"),
        _page([_row(_hash(3), 300)]),
    ])
    sleeps: list[float] = []
    marker = clock.fetch_condition(CID, tmp_path, fetcher=api, sleep=sleeps.append, pause_s=0.5)

    assert marker["pages"] == 3 and marker["rows"] == 3 and marker["skipped"] is False
    qs = [parse_qs(urlparse(u).query) for u in api.urls]
    assert qs[0] == {"condition": [CID], "limit": ["500"]}
    assert qs[1]["cursor"] == ["c1"] and qs[2]["cursor"] == ["c2"]
    assert all(q["condition"] == [CID] for q in qs)
    assert sleeps == [0.5, 0.5]  # pause between pages only
    out = pl.read_parquet(tmp_path / "trades" / f"{CID}.parquet")
    assert out["api_ts"].to_list() == [100, 200, 300]
    assert out["api_ts"].dtype == pl.Int64
    done = json.loads((tmp_path / "trades" / f"{CID}.done.json").read_text())
    assert set(done) == {"condition_id", "pages", "rows", "finished_at"}
    assert done["finished_at"].endswith("+00:00")


def test_done_marker_skips_refetch(tmp_path: Path) -> None:
    first = FakeApi([_page([_row(_hash(1), 100)])])
    clock.fetch_condition(CID, tmp_path, fetcher=first, sleep=_no_sleep)
    second = FakeApi([])  # any call would raise IndexError
    marker = clock.fetch_condition(CID, tmp_path, fetcher=second, sleep=_no_sleep)
    assert marker["skipped"] is True and marker["rows"] == 1
    assert second.urls == []


def test_retry_on_429_then_success(tmp_path: Path) -> None:
    api = FakeApi([
        clock.ClockApiError(429, "rate limited"),
        clock.ClockApiError(503, "unavailable"),
        _page([_row(_hash(1), 100)]),
    ])
    sleeps: list[float] = []
    marker = clock.fetch_condition(CID, tmp_path, fetcher=api, sleep=sleeps.append, pause_s=0.5)
    assert marker["rows"] == 1 and marker["pages"] == 1
    assert sleeps == [0.5, 1.0]  # exponential backoff
    assert len(api.urls) == 3


def test_client_error_is_not_retried_and_leaves_no_marker(tmp_path: Path) -> None:
    api = FakeApi([clock.ClockApiError(400, "bad request")])
    with pytest.raises(clock.ClockApiError):
        clock.fetch_condition(CID, tmp_path, fetcher=api, sleep=_no_sleep)
    assert len(api.urls) == 1
    assert not (tmp_path / "trades" / f"{CID}.done.json").exists()


def test_retries_exhausted_raise_without_partial_output(tmp_path: Path) -> None:
    api = FakeApi([clock.ClockApiError(429, "x")] * 3)
    with pytest.raises(clock.ClockApiError):
        clock.fetch_condition(CID, tmp_path, fetcher=api, sleep=_no_sleep, max_retries=2)
    assert len(api.urls) == 3
    assert not (tmp_path / "trades" / f"{CID}.parquet").exists()


def test_profile_fields_are_never_written(tmp_path: Path) -> None:
    api = FakeApi([_page([_row(_hash(1), 100), _row(_hash(2), 200)])])
    clock.fetch_condition(CID, tmp_path, fetcher=api, sleep=_no_sleep)
    out = pl.read_parquet(tmp_path / "trades" / f"{CID}.parquet")
    assert out.columns == TRADE_COLUMNS
    flat = " ".join(str(v) for row in out.iter_rows() for v in row)
    for leaked in ("0x1111", "Alice", "Quiet Otter", "private bio", "example.invalid"):
        assert leaked not in flat
    for field in PROFILE_FIELDS:
        assert field not in out.columns


def test_invalid_condition_id_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        clock.fetch_condition("0xabc/../../x", tmp_path, fetcher=FakeApi([]), sleep=_no_sleep)


def test_fingerprint_matches_tape_expression() -> None:
    hashes = ["0x0123456789abcdef" + "0" * 48, "0x" + "fe" * 32, "0x" + "00" * 31 + "07", "0x" + "9a" * 32]
    frame = pl.DataFrame({"transaction_hash": hashes})
    expected = frame.select(_fingerprint_expr("transaction_hash"))["tx_fingerprint"].to_list()
    assert expected == [int(h[2:18], 16) for h in hashes]


def _write_condition(out: Path, cid: str, rows: list[dict]) -> None:
    clock.fetch_condition(cid, out, fetcher=FakeApi([_page(rows)]), sleep=_no_sleep)


def test_clock_dedup_and_conflict_flag(tmp_path: Path) -> None:
    a, b, c = _hash(10), _hash(11), _hash(12)
    # tx a appears twice with the same timestamp (two fills), b disagrees across rows, c once.
    _write_condition(tmp_path, CID, [_row(a, 500), _row(a, 500), _row(c, 900)])
    _write_condition(tmp_path, CID2, [_row(b, 700), _row(b, 650)])
    manifest = clock.build_clock(tmp_path)

    out = pl.read_parquet(tmp_path / clock.CLOCK_FILE)
    assert out.schema == pl.Schema(clock.CLOCK_SCHEMA)
    assert out.height == 3
    assert out["tx_fingerprint"].is_sorted()
    rows = {r["tx_fingerprint"]: r for r in out.iter_rows(named=True)}
    assert rows[int(a[2:18], 16)] == {"tx_fingerprint": int(a[2:18], 16), "api_ts": 500,
                                      "n_api_rows": 2, "conflict": False}
    assert rows[int(b[2:18], 16)] == {"tx_fingerprint": int(b[2:18], 16), "api_ts": 650,
                                      "n_api_rows": 2, "conflict": True}
    assert rows[int(c[2:18], 16)]["n_api_rows"] == 1
    assert manifest["conflicts"] == 1
    assert manifest["trade_rows_raw"] == 5
    assert manifest["clock_rows"] == 3
    assert manifest["conditions_done"] == 2
    assert manifest["clock_sha256"] == clock._sha256(tmp_path / clock.CLOCK_FILE)


def test_build_excludes_incomplete_and_reports_missing(tmp_path: Path) -> None:
    _write_condition(tmp_path, CID, [_row(_hash(1), 100)])
    # A parquet with no done marker (crash between the two writes) must not be used.
    (tmp_path / "trades" / f"{CID2}.parquet").write_bytes(b"")
    (tmp_path / clock.CONDITIONS_FILE).write_text(
        json.dumps({"months": ["2025-01"], "conditions": [CID, CID2]}), encoding="utf-8")
    manifest = clock.build_clock(tmp_path)
    assert manifest["conditions_done"] == 1
    assert manifest["conditions_expected"] == 2
    assert manifest["conditions_missing"] == [CID2]
    assert manifest["clock_rows"] == 1


def test_build_empty_directory_writes_empty_clock(tmp_path: Path) -> None:
    manifest = clock.build_clock(tmp_path)
    assert manifest["clock_rows"] == 0 and manifest["conditions_done"] == 0
    assert pl.read_parquet(tmp_path / clock.CLOCK_FILE).schema == pl.Schema(clock.CLOCK_SCHEMA)


def test_null_timestamp_and_hash_rows_are_counted_not_joined(tmp_path: Path) -> None:
    rows = [_row(_hash(1), 100), _row(_hash(2), None), _row("not-a-hash", 300)]
    _write_condition(tmp_path, CID, rows)
    manifest = clock.build_clock(tmp_path)
    assert manifest["clock_rows"] == 1
    assert manifest["null_api_ts_rows"] == 1
    assert manifest["null_fingerprint_rows"] == 1  # "not-a-hash" has no hex fingerprint


def _tape(path: Path) -> Path:
    def ts(y, mo, d):
        return datetime(y, mo, d, 18, 0, tzinfo=timezone.utc)

    pl.DataFrame({
        "condition_id": ["c_jan", "c_jan", "c_dec", "c_nokick_jan", "c_nokick_dec", "c_null_key", None],
        "match_key": ["lg-a-2025-01-05", "lg-a-2025-01-05", "lg-b-2025-12-06", "lg-c-2025-01-09",
                      "lg-d-2025-12-20", None, "lg-e-2025-01-01"],
        "actual_kickoff_utc": [ts(2025, 1, 5), None, ts(2025, 12, 6), None, None, None, ts(2025, 1, 1)],
    }, schema_overrides={"actual_kickoff_utc": pl.Datetime("us", "UTC")}).write_parquet(path)
    return path


def test_conditions_for_uses_kickoff_then_match_key(tmp_path: Path) -> None:
    tape = _tape(tmp_path / "tape.parquet")
    assert clock.conditions_for(tape, ["2025-01"]) == ["c_jan", "c_nokick_jan"]
    assert clock.conditions_for(tape, ["2025-12"]) == ["c_dec", "c_nokick_dec"]
    both = clock.conditions_for(tape, ["2025-01", "2025-12"])
    assert both == sorted(["c_jan", "c_nokick_jan", "c_dec", "c_nokick_dec"])


def test_conditions_for_rejects_2026(tmp_path: Path) -> None:
    tape = _tape(tmp_path / "tape.parquet")
    with pytest.raises(ValueError):
        clock.conditions_for(tape, ["2026-01"])
