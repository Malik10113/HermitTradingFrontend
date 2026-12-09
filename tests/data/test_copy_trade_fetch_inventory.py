"""Offline tests for the wallet-inventory fetcher.

The Data API is replaced by a canned transport and ``sleep`` is a recorder, so
nothing here touches the network or waits.  The fetcher is exercised through
``main`` so the CLI contract -- plan, resume, retry accounting, partial runs and
deterministic artifacts -- is what is tested.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
from pathlib import Path

import polars as pl
import pytest

from backend import config
from backend.data.copy_trade.onchain import ACTIVITY_COLUMNS, ACTIVITY_TYPES, SNAPSHOT_COLUMNS

W1 = "0x" + "1" * 40
W2 = "0x" + "2" * 40
W3 = "0x" + "3" * 40
D1 = "2024-08-31"
D2 = "2024-09-30"


def _load_script():
    path = Path(config.ROOT) / "scripts" / "fetch_wallet_inventory.py"
    spec = importlib.util.spec_from_file_location("htf_fetch_wallet_inventory", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


SCRIPT = _load_script()


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _page(rows, next_cursor):
    return {
        "data": rows,
        "pagination": {
            "limit": 1000,
            "offset": 0,
            "has_more": next_cursor is not None,
            "next_cursor": next_cursor,
        },
    }


def _activity_row(wallet, ts, *, kind="TRADE", token="111", tx=None, **extra):
    row = {
        "proxy_wallet": wallet,
        "timestamp": ts,
        "type": kind,
        "condition_id": "0xcondition",
        "asset": token,
        "side": "BUY",
        "size": 10.0,
        "usdc_size": 5.5,
        "price": 0.55,
        "outcome_index": 0,
        "transaction_hash": tx or f"0x{ts:064x}",
        "event_slug": "event-slug",
        "title": "Event title",
        # Fields without a canonical column must be dropped, never stored.
        "bio": "drop me",
        "icon": "drop me",
        "name": "drop me",
    }
    row.update(extra)
    return row


def _snapshot_row(wallet, asset, size=1.0, **extra):
    row = {
        "proxy_wallet": wallet,
        "asset": asset,
        "condition_id": "0xcondition",
        "outcome": "Yes",
        "size": size,
        "avg_price": 0.5,
        "cost_basis": 0.5,
        "value": 0.5,
        "logo": "drop me",
    }
    row.update(extra)
    return row


STATUS = {
    "computed_at": 1725000000,
    "age_seconds": 12,
    "serving": {"activity": "ok", "positions": "ok"},
    "ingestion": {"lag_seconds": 3},
}


class FakeAPI:
    """Canned pages, keyed by ``(path, user, cursor)``; no sockets, no clock."""

    def __init__(self, activity, snapshots, *, status=None, errors=None, interrupt_after=None):
        self.activity = activity
        self.snapshots = snapshots
        self.status = STATUS if status is None else status
        self.errors = {key: list(value) for key, value in (errors or {}).items()}
        self.interrupt_after = interrupt_after
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, path, params):
        params = dict(params)
        self.calls.append((path, params))
        if self.interrupt_after is not None and len(self.calls) > self.interrupt_after:
            raise RuntimeError("transport interrupted")
        if path == "/status":
            return {"data": dict(self.status)}
        if path == "/activity":
            wallet = params["user"]
            cursor = params.get("cursor")
            pending = self.errors.get(("activity", wallet, cursor))
            if pending:
                raise pending.pop(0)
            return _resolve(self.activity[wallet], cursor, "activity", wallet)
        if path == "/positions/snapshot":
            key = (params["user"], params["date"])
            cursor = params.get("cursor")
            pending = self.errors.get(("snapshot", key[0], key[1], cursor))
            if pending:
                raise pending.pop(0)
            return _resolve(self.snapshots[key], cursor, "snapshot", key)
        raise AssertionError(f"unexpected path {path!r}")


def _resolve(pages, cursor, kind, key):
    if cursor is None:
        return pages[0]
    for earlier, later in zip(pages, pages[1:]):
        if earlier["pagination"]["next_cursor"] == cursor:
            return later
    raise AssertionError(f"unknown {kind} cursor {cursor!r} for {key!r}")


def _fixture(*, two_wallets=True):
    activity = {
        W1: [
            _page(
                [
                    _activity_row(W1, 1725000000),
                    _activity_row(W1, 1725000060, tx="0x" + "a" * 64),
                ],
                "activity-W1-1",
            ),
            _page(
                [_activity_row(W1, 1725000120, kind="MERGE", tx="0x" + "b" * 64)],
                None,
            ),
        ],
        W2: [
            _page(
                [
                    _activity_row(W2, 1725000180, tx="0x" + "c" * 64),
                    _activity_row(W2, 1725000240, kind="REDEEM", tx="0x" + "d" * 64),
                ],
                "activity-W2-1",
            ),
            _page([_activity_row(W2, 1725000300, tx="0x" + "e" * 64)], None),
        ],
    }
    snapshots = {
        (W1, D1): [_page([_snapshot_row(W1, "111"), _snapshot_row(W1, "222")], None)],
        (W1, D2): [_page([], None)],
        (W2, D1): [_page([_snapshot_row(W2, "333")], "snapshot-W2-1"), _page([], None)],
        (W2, D2): [_page([_snapshot_row(W2, "444")], None)],
    }
    if not two_wallets:
        activity = {W1: activity[W1]}
        snapshots = {key: value for key, value in snapshots.items() if key[0] == W1}
    return activity, snapshots


def _membership(tmp_path, wallets):
    path = tmp_path / "walkforward_consistency.json"
    path.write_text(
        json.dumps(
            {
                "memberships": {
                    "A": {"2024-08": [wallets[0]], "2024-09": [wallets[0]]},
                    "B": {"2024-09": [wallets[-1]]},
                }
            }
        ),
        encoding="utf-8",
    )
    return path


def _argv(membership, out_dir, dates):
    return [
        "--membership",
        str(membership),
        "--out-dir",
        str(out_dir),
        "--dates",
        dates,
    ]


def _three_wallet_fixture():
    """The two-wallet fixture plus an independent third wallet."""

    activity, snapshots = _fixture()
    activity[W3] = [
        _page([_activity_row(W3, 1725000360, tx="0x" + "f" * 64)], "activity-W3-1"),
        _page([_activity_row(W3, 1725000420, kind="MERGE", tx="0x" + "1" * 64)], None),
    ]
    snapshots[(W3, D1)] = [_page([_snapshot_row(W3, "555")], None)]
    snapshots[(W3, D2)] = [_page([_snapshot_row(W3, "666")], None)]
    return activity, snapshots


def _wallets_file(tmp_path, wallets, name="wallets.json"):
    path = tmp_path / name
    path.write_text(json.dumps(list(wallets)), encoding="utf-8")
    return path


def _wallet_argv(wallets_path, out_dir, dates, *extra):
    return [
        "--wallets",
        str(wallets_path),
        "--out-dir",
        str(out_dir),
        "--dates",
        dates,
        *extra,
    ]


def _noop(_seconds):
    return None


def _run(script, argv, api, *, sleeps=None, sleep=None, clock=None):
    kwargs = {
        "transport": api,
        "sleep": sleep if sleep is not None else (sleeps.append if sleeps is not None else _noop),
    }
    if clock is not None:
        kwargs["clock"] = clock
    return script.main(argv, **kwargs)


def _read(path):
    return pl.read_parquet(path)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_fetch_writes_canonical_parquet_and_manifest(tmp_path):
    activity, snapshots = _fixture()
    api = FakeAPI(activity, snapshots)
    membership = _membership(tmp_path, [W1, W2])
    out_dir = tmp_path / "out"

    assert _run(SCRIPT, _argv(membership, out_dir, f"{D1},{D2}"), api) == 0

    frame = _read(out_dir / "activity.parquet")
    assert frame.columns == list(ACTIVITY_COLUMNS)
    assert frame.height == 6
    assert frame["wallet"].to_list() == [W1, W1, W1, W2, W2, W2]
    assert frame["timestamp"].to_list() == sorted(frame["timestamp"].to_list())
    assert "bio" not in frame.columns and "proxy_wallet" not in frame.columns

    snap = _read(out_dir / "snapshots.parquet")
    assert snap.columns == list(SNAPSHOT_COLUMNS)
    assert snap.height == 4
    assert snap["date"].to_list() == sorted(snap["date"].to_list())
    assert snap["asset"].to_list() == ["111", "222", "333", "444"]

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest) == {
        "schema",
        "api",
        "params",
        "wallets",
        "requests",
        "files",
        "fetched_at",
        "data_version",
    }
    assert manifest["schema"] == SCRIPT.FETCH_SCHEMA
    assert manifest["api"] == {"base": SCRIPT.API_BASE, "status": STATUS}
    assert set(manifest["params"]) == {
        "start",
        "dates",
        "rps",
        "page_size",
        "membership",
        "variant",
        "max_wallets",
        "activity_types",
        "include_deposits",
    }
    assert manifest["params"]["start"] == 1
    assert manifest["params"]["dates"] == [D1, D2]
    assert manifest["params"]["rps"] == 15
    assert manifest["params"]["page_size"] == SCRIPT.DEFAULT_PAGE_SIZE
    assert manifest["params"]["variant"] is None
    assert manifest["params"]["max_wallets"] is None
    assert manifest["params"]["activity_types"] == sorted(ACTIVITY_TYPES)
    assert manifest["params"]["include_deposits"] is False
    assert set(manifest["wallets"]) == {"count", "sha256"}
    assert manifest["wallets"]["count"] == 2
    assert set(manifest["requests"]) == {
        "activity_pages",
        "snapshot_pages",
        "retries",
        "failed",
        "skipped_dates",
    }
    assert manifest["requests"]["activity_pages"] == 4
    assert manifest["requests"]["snapshot_pages"] == 5
    assert manifest["requests"]["retries"] == 0
    assert manifest["requests"]["failed"] == []
    assert set(manifest["files"]) == {"activity.parquet", "snapshots.parquet"}
    for record in manifest["files"].values():
        assert set(record) == {"rows", "bytes", "sha256"}
    assert manifest["files"]["activity.parquet"]["rows"] == 6
    assert manifest["files"]["snapshots.parquet"]["rows"] == 4
    assert isinstance(manifest["fetched_at"], str) and manifest["fetched_at"].endswith("Z")
    assert len(manifest["data_version"]) == 64

    # The checkpoint records a clean finish and the same counters.
    checkpoint = json.loads((out_dir / "checkpoint.json").read_text(encoding="utf-8"))
    assert checkpoint["schema"] == SCRIPT.CHECKPOINT_SCHEMA
    assert "current" not in checkpoint
    assert checkpoint["pending"] == {}
    assert checkpoint["completed_wallets"] == [W1, W2]


def test_data_version_is_stable_across_identical_runs(tmp_path):
    membership = _membership(tmp_path, [W1, W2])
    manifests = []
    for name in ("one", "two"):
        activity, snapshots = _fixture()
        out_dir = tmp_path / name
        api = FakeAPI(activity, snapshots)
        assert _run(SCRIPT, _argv(membership, out_dir, f"{D1},{D2}"), api) == 0
        manifests.append(json.loads((out_dir / "manifest.json").read_text(encoding="utf-8")))

    first, second = manifests
    assert first["data_version"] == second["data_version"]
    assert first["files"] == second["files"]


def test_duplicate_rows_are_dropped(tmp_path):
    activity, snapshots = _fixture(two_wallets=False)
    duplicate = dict(activity[W1][0]["data"][0])
    activity[W1][0]["data"].append(duplicate)
    api = FakeAPI(activity, snapshots)
    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"

    assert _run(SCRIPT, _argv(membership, out_dir, D1), api) == 0
    assert _read(out_dir / "activity.parquet").height == 3


# ---------------------------------------------------------------------------
# Throttling and retries
# ---------------------------------------------------------------------------


def test_429_retries_once_and_honours_retry_after(tmp_path):
    activity, snapshots = _fixture(two_wallets=False)
    error = SCRIPT.TransportError(429, "slow down", retry_after=1.0)
    api = FakeAPI(activity, snapshots, errors={("activity", W1, None): [error]})
    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    sleeps: list[float] = []

    assert _run(SCRIPT, _argv(membership, out_dir, D1), api, sleeps=sleeps) == 0

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["requests"]["retries"] == 1
    assert manifest["requests"]["failed"] == []
    assert any(delay >= 1.0 for delay in sleeps)


def test_wallet_failing_five_times_is_skipped_then_partial_is_allowed(tmp_path):
    membership = _membership(tmp_path, [W1, W2])

    activity, snapshots = _fixture()
    failing = [
        SCRIPT.TransportError(500, "boom") for _ in range(SCRIPT.MAX_ATTEMPTS)
    ]
    api = FakeAPI(activity, snapshots, errors={("activity", W2, None): failing})
    out_dir = tmp_path / "strict"
    assert _run(SCRIPT, _argv(membership, out_dir, D1), api) == 1

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["requests"]["failed"] == [W2]
    allowed = _read(out_dir / "activity.parquet")
    assert allowed["wallet"].unique().to_list() == [W1]
    assert _read(out_dir / "snapshots.parquet")["wallet"].unique().to_list() == [W1]

    activity, snapshots = _fixture()
    failing = [SCRIPT.TransportError(500, "boom") for _ in range(SCRIPT.MAX_ATTEMPTS)]
    api = FakeAPI(activity, snapshots, errors={("activity", W2, None): failing})
    out_dir = tmp_path / "partial"
    argv = _argv(membership, out_dir, D1) + ["--allow-partial"]
    assert _run(SCRIPT, argv, api) == 0
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["requests"]["failed"] == [W2]
    assert _read(out_dir / "activity.parquet")["wallet"].unique().to_list() == [W1]


# ---------------------------------------------------------------------------
# Resume
# ---------------------------------------------------------------------------


def test_resume_skips_completed_wallet_and_continues_mid_wallet(tmp_path):
    membership = _membership(tmp_path, [W1, W2])

    # Uninterrupted reference run.
    activity, snapshots = _fixture()
    reference_dir = tmp_path / "reference"
    reference = FakeAPI(activity, snapshots)
    assert _run(SCRIPT, _argv(membership, reference_dir, D1), reference) == 0
    expected_activity = _read(reference_dir / "activity.parquet").height
    expected_snapshots = _read(reference_dir / "snapshots.parquet").height

    # First run: status, W1 activity (x2), W1 snapshot, W2 activity page 1; the
    # sixth call (W2's second activity page) interrupts the process.
    activity, snapshots = _fixture()
    interrupted_dir = tmp_path / "interrupted"
    interrupting = FakeAPI(activity, snapshots, interrupt_after=5)
    assert _run(SCRIPT, _argv(membership, interrupted_dir, D1), interrupting) == 1

    checkpoint = json.loads(
        (interrupted_dir / "checkpoint.json").read_text(encoding="utf-8")
    )
    assert checkpoint["completed_wallets"] == [W1]
    assert checkpoint["pending"] == {
        W2: {"phase": "activity", "date": None, "cursor": "activity-W2-1"}
    }

    # Second run: W1 is never fetched again and W2 starts at its stored cursor.
    activity, snapshots = _fixture()
    resumed = FakeAPI(activity, snapshots)
    argv = _argv(membership, interrupted_dir, D1) + ["--resume"]
    assert _run(SCRIPT, argv, resumed) == 0

    assert not [params for path, params in resumed.calls if params.get("user") == W1]
    w2_activity = [
        params
        for path, params in resumed.calls
        if path == "/activity" and params.get("user") == W2
    ]
    assert w2_activity[0]["cursor"] == "activity-W2-1"
    assert _read(interrupted_dir / "activity.parquet").height == expected_activity
    assert _read(interrupted_dir / "snapshots.parquet").height == expected_snapshots

    manifest = json.loads(
        (interrupted_dir / "manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["requests"]["failed"] == []
    assert manifest["data_version"] == json.loads(
        (reference_dir / "manifest.json").read_text(encoding="utf-8")
    )["data_version"]


class QuotaAPI:
    """``FakeAPI`` that only lets a per-wallet number of page calls through.

    Once a wallet's quota is spent every further call raises ``TransportError``,
    so the fetcher exhausts ``MAX_ATTEMPTS`` and moves on to the next wallet --
    both wallets are left mid-fetch by one run.
    """

    def __init__(self, activity, snapshots, quota):
        self.inner = FakeAPI(activity, snapshots)
        self.quota = dict(quota)
        self.calls = self.inner.calls

    def __call__(self, path, params):
        wallet = params.get("user")
        if path in ("/activity", "/positions/snapshot") and wallet is not None:
            remaining = self.quota.get(wallet, 0)
            if remaining <= 0:
                self.calls.append((path, dict(params)))
                raise SCRIPT.TransportError(503, "slow page")
            self.quota[wallet] = remaining - 1
        return self.inner(path, params)


def _checkpoint(out_dir):
    return json.loads((out_dir / "checkpoint.json").read_text(encoding="utf-8"))


def test_resume_continues_every_interrupted_wallet(tmp_path):
    membership = _membership(tmp_path, [W1, W2])

    # Uninterrupted reference run.
    reference_dir = tmp_path / "reference"
    reference = FakeAPI(*_fixture())
    assert _run(SCRIPT, _argv(membership, reference_dir, D1), reference) == 0
    expected_activity = _read(reference_dir / "activity.parquet").height
    expected_snapshots = _read(reference_dir / "snapshots.parquet").height

    # Run one: W1 stages its first activity page then fails on page two; W2
    # fails before its first page.  Both stay pending.
    out_dir = tmp_path / "interrupted"
    first = QuotaAPI(*_fixture(), quota={W1: 1, W2: 0})
    assert _run(SCRIPT, _argv(membership, out_dir, D1), first) == 1

    checkpoint = _checkpoint(out_dir)
    assert checkpoint["schema"] == SCRIPT.CHECKPOINT_SCHEMA
    assert checkpoint["completed_wallets"] == []
    assert checkpoint["pending"] == {
        W1: {"phase": "activity", "date": None, "cursor": "activity-W1-1"},
        W2: {"phase": "activity", "date": None, "cursor": None},
    }
    assert checkpoint["requests"]["failed"] == [W1, W2]
    staged = SCRIPT._read_jsonl(out_dir / ".staging" / f"activity-{W1}.jsonl")
    assert len(staged) == 2

    # Run two: neither wallet refetches a page it already staged, W2 starts from
    # page one, and the result matches the uninterrupted run.
    resumed = FakeAPI(*_fixture())
    argv = _argv(membership, out_dir, D1) + ["--resume"]
    assert _run(SCRIPT, argv, resumed) == 0

    w1_pages = [p for path, p in resumed.calls if path == "/activity" and p["user"] == W1]
    w2_pages = [p for path, p in resumed.calls if path == "/activity" and p["user"] == W2]
    assert [p.get("cursor") for p in w1_pages] == ["activity-W1-1"]
    assert [p.get("cursor") for p in w2_pages] == [None, "activity-W2-1"]

    assert _read(out_dir / "activity.parquet").height == expected_activity
    assert _read(out_dir / "snapshots.parquet").height == expected_snapshots

    checkpoint = _checkpoint(out_dir)
    assert checkpoint["pending"] == {}
    assert checkpoint["completed_wallets"] == [W1, W2]
    assert checkpoint["requests"]["failed"] == []


def test_failed_wallet_keeps_its_cursor_for_the_next_attempt(tmp_path):
    membership = _membership(tmp_path, [W1])

    out_dir = tmp_path / "out"
    failing = [SCRIPT.TransportError(500, "boom") for _ in range(SCRIPT.MAX_ATTEMPTS)]
    api = FakeAPI(
        *_fixture(two_wallets=False),
        errors={("activity", W1, "activity-W1-1"): failing},
    )
    assert _run(SCRIPT, _argv(membership, out_dir, D1), api) == 1

    checkpoint = _checkpoint(out_dir)
    assert checkpoint["pending"] == {
        W1: {"phase": "activity", "date": None, "cursor": "activity-W1-1"}
    }
    assert checkpoint["requests"]["failed"] == [W1]
    assert checkpoint["completed_wallets"] == []
    assert len(SCRIPT._read_jsonl(out_dir / ".staging" / f"activity-{W1}.jsonl")) == 2

    # The healthy retry resumes at page two: page one is never requested again.
    retried = FakeAPI(*_fixture(two_wallets=False))
    assert _run(SCRIPT, _argv(membership, out_dir, D1) + ["--resume"], retried) == 0
    w1_pages = [p for path, p in retried.calls if path == "/activity"]
    assert w1_pages[0]["cursor"] == "activity-W1-1"
    assert all(p.get("cursor") is not None for p in w1_pages)
    assert _read(out_dir / "activity.parquet").height == 3

    checkpoint = _checkpoint(out_dir)
    assert checkpoint["pending"] == {}
    assert checkpoint["completed_wallets"] == [W1]
    assert checkpoint["requests"]["failed"] == []


def test_legacy_checkpoint_v1_is_upgraded(tmp_path):
    membership = _membership(tmp_path, [W1])
    activity, snapshots = _fixture(two_wallets=False)
    out_dir = tmp_path / "v1"
    staging = out_dir / ".staging"
    staging.mkdir(parents=True)
    staged_rows = activity[W1][0]["data"]
    (staging / f"activity-{W1}.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in staged_rows), encoding="utf-8"
    )
    legacy = {
        "schema": SCRIPT.CHECKPOINT_SCHEMA_V1,
        "wallets_sha256": SCRIPT._wallet_digest([W1]),
        "dates": [D1],
        "completed_wallets": [],
        "current": {
            "wallet": W1,
            "phase": "activity",
            "cursor": "activity-W1-1",
            "date": None,
        },
        "requests": {"activity_pages": 1, "snapshot_pages": 0, "retries": 0, "failed": []},
    }
    (out_dir / "checkpoint.json").write_text(json.dumps(legacy), encoding="utf-8")

    resumed = FakeAPI(activity, snapshots)
    assert _run(SCRIPT, _argv(membership, out_dir, D1) + ["--resume"], resumed) == 0

    calls = [p for path, p in resumed.calls if path == "/activity"]
    assert calls and all(p.get("cursor") is not None for p in calls)
    assert calls[0]["cursor"] == "activity-W1-1"
    assert _read(out_dir / "activity.parquet").height == 3

    checkpoint = _checkpoint(out_dir)
    assert checkpoint["schema"] == SCRIPT.CHECKPOINT_SCHEMA
    assert "current" not in checkpoint
    assert checkpoint["pending"] == {}
    assert checkpoint["completed_wallets"] == [W1]


def _deep_fixture():
    """Two wallets with three activity pages each, so an interruption can leave
    a wallet two pages in rather than on its first page."""

    activity = {
        W1: [
            _page([_activity_row(W1, 1725000000)], "W1-1"),
            _page([_activity_row(W1, 1725000060, tx="0x" + "a" * 64)], "W1-2"),
            _page(
                [_activity_row(W1, 1725000120, kind="MERGE", tx="0x" + "b" * 64)],
                None,
            ),
        ],
        W2: [
            _page([_activity_row(W2, 1725000180, tx="0x" + "c" * 64)], "W2-1"),
            _page(
                [_activity_row(W2, 1725000240, kind="REDEEM", tx="0x" + "d" * 64)],
                "W2-2",
            ),
            _page([_activity_row(W2, 1725000300, tx="0x" + "e" * 64)], None),
        ],
    }
    snapshots = {
        (W1, D1): [_page([_snapshot_row(W1, "111")], None)],
        (W1, D2): [_page([], None)],
        (W2, D1): [_page([_snapshot_row(W2, "333")], None)],
        (W2, D2): [_page([_snapshot_row(W2, "444")], None)],
    }
    return activity, snapshots


def test_interrupted_wallet_keeps_its_page_cursor(tmp_path):
    """Wallet 1 dies two pages in, wallet 2 one page in; both keep their cursor."""

    membership = _membership(tmp_path, [W1, W2])

    reference_dir = tmp_path / "reference"
    reference_api = FakeAPI(*_deep_fixture())
    assert _run(SCRIPT, _argv(membership, reference_dir, f"{D1},{D2}"), reference_api) == 0
    reference = _checkpoint(reference_dir)
    expected_activity = _read(reference_dir / "activity.parquet").height
    expected_snapshots = _read(reference_dir / "snapshots.parquet").height
    assert expected_activity == 6

    out_dir = tmp_path / "interrupted"
    first = QuotaAPI(*_deep_fixture(), quota={W1: 2, W2: 1})
    assert _run(SCRIPT, _argv(membership, out_dir, f"{D1},{D2}"), first) == 1

    checkpoint = _checkpoint(out_dir)
    assert checkpoint["completed_wallets"] == []
    assert checkpoint["pending"] == {
        W1: {"phase": "activity", "date": None, "cursor": "W1-2"},
        W2: {"phase": "activity", "date": None, "cursor": "W2-1"},
    }
    assert checkpoint["requests"]["failed"] == [W1, W2]
    assert len(SCRIPT._read_jsonl(out_dir / ".staging" / f"activity-{W1}.jsonl")) == 2
    assert len(SCRIPT._read_jsonl(out_dir / ".staging" / f"activity-{W2}.jsonl")) == 1

    resumed = FakeAPI(*_deep_fixture())
    argv = _argv(membership, out_dir, f"{D1},{D2}") + ["--resume"]
    assert _run(SCRIPT, argv, resumed) == 0

    w1_pages = [p for path, p in resumed.calls if path == "/activity" and p["user"] == W1]
    w2_pages = [p for path, p in resumed.calls if path == "/activity" and p["user"] == W2]
    # Neither wallet is asked for a page it already staged: W1 continues at the
    # page its second staged page pointed at, W2 at its first staged page's.
    assert [p.get("cursor") for p in w1_pages] == ["W1-2"]
    assert [p.get("cursor") for p in w2_pages] == ["W2-1", "W2-2"]

    assert _read(out_dir / "activity.parquet").height == expected_activity
    assert _read(out_dir / "snapshots.parquet").height == expected_snapshots

    checkpoint = _checkpoint(out_dir)
    assert checkpoint["pending"] == {}
    assert checkpoint["completed_wallets"] == [W1, W2]
    assert checkpoint["requests"]["failed"] == []
    assert checkpoint["wallets_sha256"] == reference["wallets_sha256"]


def test_snapshot_phase_boundary_does_not_refetch_activity(tmp_path):
    """A wallet that finishes activity then fails must not replay its pages."""

    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    # Three activity pages, then the first snapshot request burns every attempt.
    first = QuotaAPI(*_deep_fixture(), quota={W1: 3})
    assert _run(SCRIPT, _argv(membership, out_dir, f"{D1},{D2}"), first) == 1

    checkpoint = _checkpoint(out_dir)
    assert checkpoint["pending"] == {
        W1: {"phase": "snapshots", "date": D1, "cursor": None}
    }
    assert checkpoint["requests"]["failed"] == [W1]
    assert len(SCRIPT._read_jsonl(out_dir / ".staging" / f"activity-{W1}.jsonl")) == 3

    resumed = FakeAPI(*_deep_fixture())
    assert _run(SCRIPT, _argv(membership, out_dir, f"{D1},{D2}") + ["--resume"], resumed) == 0

    assert not [p for path, p in resumed.calls if path == "/activity"]
    assert _read(out_dir / "activity.parquet").height == 3
    checkpoint = _checkpoint(out_dir)
    assert checkpoint["pending"] == {}
    assert checkpoint["completed_wallets"] == [W1]


def test_snapshot_date_boundary_does_not_refetch_the_previous_date(tmp_path):
    """Finishing one snapshot date advances the pending date, not just the cursor."""

    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    # Three activity pages and the D1 snapshot page, then D2 fails.
    first = QuotaAPI(*_deep_fixture(), quota={W1: 4})
    assert _run(SCRIPT, _argv(membership, out_dir, f"{D1},{D2}"), first) == 1

    checkpoint = _checkpoint(out_dir)
    assert checkpoint["pending"] == {
        W1: {"phase": "snapshots", "date": D2, "cursor": None}
    }

    resumed = FakeAPI(*_deep_fixture())
    assert _run(SCRIPT, _argv(membership, out_dir, f"{D1},{D2}") + ["--resume"], resumed) == 0

    snapshot_days = [
        p["date"] for path, p in resumed.calls if path == "/positions/snapshot"
    ]
    assert snapshot_days == [D2]
    assert _read(out_dir / "snapshots.parquet").height == 1
    assert _checkpoint(out_dir)["completed_wallets"] == [W1]


def test_legacy_v1_failed_wallets_restart_cleanly(tmp_path):
    """A v1 checkpoint seeds the in-flight wallet; its lost siblings start over."""

    membership = _membership(tmp_path, [W1, W2])
    reference_dir = tmp_path / "reference"
    assert _run(SCRIPT, _argv(membership, reference_dir, D1), FakeAPI(*_fixture())) == 0
    expected_activity = _read(reference_dir / "activity.parquet").height

    activity, snapshots = _fixture()
    out_dir = tmp_path / "v1"
    staging = out_dir / ".staging"
    staging.mkdir(parents=True)
    (staging / f"activity-{W1}.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in activity[W1][0]["data"]),
        encoding="utf-8",
    )
    # W2 failed before v2 existed: partial rows with no cursor.  They must be
    # dropped so restarting from page one cannot duplicate them.
    (staging / f"activity-{W2}.jsonl").write_text(
        "".join(json.dumps(row) + "\n" for row in activity[W2][0]["data"]),
        encoding="utf-8",
    )
    legacy = {
        "schema": SCRIPT.CHECKPOINT_SCHEMA_V1,
        "wallets_sha256": SCRIPT._wallet_digest([W1, W2]),
        "dates": [D1],
        "completed_wallets": [],
        "current": {
            "wallet": W1,
            "phase": "activity",
            "cursor": "activity-W1-1",
            "date": None,
        },
        "requests": {"activity_pages": 2, "snapshot_pages": 0, "retries": 0, "failed": [W2]},
    }
    (out_dir / "checkpoint.json").write_text(json.dumps(legacy), encoding="utf-8")

    resumed = FakeAPI(activity, snapshots)
    assert _run(SCRIPT, _argv(membership, out_dir, D1) + ["--resume"], resumed) == 0

    w1_pages = [p for path, p in resumed.calls if path == "/activity" and p["user"] == W1]
    w2_pages = [p for path, p in resumed.calls if path == "/activity" and p["user"] == W2]
    assert [p.get("cursor") for p in w1_pages] == ["activity-W1-1"]
    assert [p.get("cursor") for p in w2_pages] == [None, "activity-W2-1"]

    assert _read(out_dir / "activity.parquet").height == expected_activity
    checkpoint = _checkpoint(out_dir)
    assert checkpoint["schema"] == SCRIPT.CHECKPOINT_SCHEMA
    assert "current" not in checkpoint
    assert checkpoint["pending"] == {}
    assert checkpoint["completed_wallets"] == [W1, W2]
    assert checkpoint["requests"]["failed"] == []


def test_page_size_is_recorded_and_used(tmp_path):
    api = FakeAPI(*_fixture(two_wallets=False))
    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    argv = _argv(membership, out_dir, D1) + ["--page-size", "250"]

    assert _run(SCRIPT, argv, api) == 0

    page_calls = [
        params
        for path, params in api.calls
        if path in ("/activity", "/positions/snapshot")
    ]
    assert page_calls
    assert {params["limit"] for params in page_calls} == {250}
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["params"]["page_size"] == 250


@pytest.mark.parametrize("page_size", ["50", "2000"])
def test_out_of_range_page_size_exits_two(tmp_path, capsys, page_size):
    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    argv = _argv(membership, out_dir, D1) + ["--page-size", page_size]
    assert _run(SCRIPT, argv, FakeAPI(*_fixture())) == 2
    captured = capsys.readouterr()
    assert "--page-size" in captured.err
    assert "Traceback" not in captured.err
    assert not out_dir.exists()


# ---------------------------------------------------------------------------
# Plan and input failures
# ---------------------------------------------------------------------------

def test_dry_run_prints_plan_and_writes_nothing(tmp_path, capsys):
    membership = _membership(tmp_path, [W1, W2])
    out_dir = tmp_path / "out"
    argv = _argv(membership, out_dir, f"{D1},{D2}") + ["--dry-run"]

    assert _run(SCRIPT, argv, FakeAPI(*_fixture())) == 0

    printed = capsys.readouterr().out
    assert "wallets: 2" in printed
    assert f"date: {D1}" in printed
    assert "estimated_pages: 6" in printed
    assert "dry_run: true" in printed
    assert not out_dir.exists()


def test_missing_membership_exits_two_with_one_line(tmp_path, capsys):
    out_dir = tmp_path / "out"
    argv = [
        "--membership",
        str(tmp_path / "absent.json"),
        "--out-dir",
        str(out_dir),
    ]
    assert _run(SCRIPT, argv, FakeAPI(*_fixture())) == 2
    captured = capsys.readouterr()
    assert captured.err.count("\n") == 1
    assert "Traceback" not in captured.err
    assert "not found" in captured.err
    assert not out_dir.exists()


def test_malformed_wallet_list_exits_two(tmp_path, capsys):
    wallets_path = tmp_path / "wallets.json"
    wallets_path.write_text(json.dumps(["not-a-wallet"]), encoding="utf-8")
    argv = [
        "--wallets",
        str(wallets_path),
        "--out-dir",
        str(tmp_path / "out"),
    ]
    assert _run(SCRIPT, argv, FakeAPI(*_fixture())) == 2
    captured = capsys.readouterr()
    assert captured.err.count("\n") == 1
    assert "malformed" in captured.err


@pytest.mark.parametrize("rps", ["0", "25"])
def test_out_of_range_rps_exits_two(tmp_path, capsys, rps):
    membership = _membership(tmp_path, [W1])
    argv = _argv(membership, tmp_path / "out", D1) + ["--rps", rps]
    assert _run(SCRIPT, argv, FakeAPI(*_fixture())) == 2
    captured = capsys.readouterr()
    assert "--rps" in captured.err
    assert "Traceback" not in captured.err


# ---------------------------------------------------------------------------
# Activity-type scope
# ---------------------------------------------------------------------------


def _activity_params(api):
    return [params for path, params in api.calls if path == "/activity"]


def test_activity_types_are_sent_and_recorded(tmp_path):
    """``--activity-types`` scopes every page and the manifest says so."""

    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    api = FakeAPI(*_fixture(two_wallets=False))
    argv = _argv(membership, out_dir, f"{D1},{D2}") + [
        "--activity-types",
        "split,merge",
    ]

    assert _run(SCRIPT, argv, api) == 0

    calls = _activity_params(api)
    assert calls
    assert {call["type"] for call in calls} == {"MERGE,SPLIT"}
    assert {call["exclude_deposits_withdrawals"] for call in calls} == {"true"}

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["params"]["activity_types"] == ["MERGE", "SPLIT"]
    assert manifest["params"]["include_deposits"] is False

    # The scoped artifact holds only the requested types, even if a server
    # version ignored the query (the fake returns the whole fixture).
    frame = _read(out_dir / "activity.parquet")
    assert frame["type"].unique().to_list() == ["MERGE"]
    assert frame.height == 1


def test_exclude_trades_requests_every_other_type(tmp_path):
    expected = sorted(kind for kind in ACTIVITY_TYPES if kind != "TRADE")
    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    api = FakeAPI(*_fixture(two_wallets=False))
    argv = _argv(membership, out_dir, f"{D1},{D2}") + ["--exclude-trades"]

    assert _run(SCRIPT, argv, api) == 0

    calls = _activity_params(api)
    assert calls
    assert {call["type"] for call in calls} == {",".join(expected)}
    assert {call["exclude_deposits_withdrawals"] for call in calls} == {"true"}

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["params"]["activity_types"] == expected
    assert manifest["params"]["include_deposits"] is False
    assert "TRADE" not in manifest["params"]["activity_types"]

    frame = _read(out_dir / "activity.parquet")
    assert set(frame["type"].to_list()) == {"MERGE"}


def test_deposit_scope_turns_off_the_api_exclusion(tmp_path):
    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    api = FakeAPI(*_fixture(two_wallets=False))
    argv = _argv(membership, out_dir, D1) + ["--activity-types", "deposit"]

    assert _run(SCRIPT, argv, api) == 0

    calls = _activity_params(api)
    assert calls
    assert {call["type"] for call in calls} == {"DEPOSIT"}
    assert {call["exclude_deposits_withdrawals"] for call in calls} == {"false"}

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["params"]["activity_types"] == ["DEPOSIT"]
    assert manifest["params"]["include_deposits"] is True


def test_unknown_activity_type_exits_two_with_one_line(tmp_path, capsys):
    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    argv = _argv(membership, out_dir, D1) + ["--activity-types", "split,nope"]

    assert _run(SCRIPT, argv, FakeAPI(*_fixture())) == 2
    captured = capsys.readouterr()
    assert captured.err.count("\n") == 1
    assert "nope" in captured.err.lower()
    assert "Traceback" not in captured.err
    assert not out_dir.exists()


def test_exclude_trades_and_activity_types_are_mutually_exclusive(tmp_path, capsys):
    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    argv = _argv(membership, out_dir, D1) + ["--exclude-trades", "--activity-types", "MERGE"]

    assert _run(SCRIPT, argv, FakeAPI(*_fixture())) == 2
    captured = capsys.readouterr()
    assert captured.err.count("\n") == 1
    assert "--exclude-trades" in captured.err
    assert not out_dir.exists()


def test_scope_hash_folds_the_activity_types(tmp_path):
    membership = _membership(tmp_path, [W1])
    default_dir = tmp_path / "default"
    scoped_dir = tmp_path / "scoped"
    assert _run(SCRIPT, _argv(membership, default_dir, D1), FakeAPI(*_fixture())) == 0
    assert (
        _run(
            SCRIPT,
            _argv(membership, scoped_dir, D1) + ["--exclude-trades"],
            FakeAPI(*_fixture()),
        )
        == 0
    )

    default = _checkpoint(default_dir)
    scoped = _checkpoint(scoped_dir)
    assert default["scope_sha256"] != scoped["scope_sha256"]
    assert default["scope_sha256"] == default["wallets_sha256"]

    default_manifest = json.loads((default_dir / "manifest.json").read_text(encoding="utf-8"))
    scoped_manifest = json.loads((scoped_dir / "manifest.json").read_text(encoding="utf-8"))
    assert default_manifest["wallets"]["sha256"] != scoped_manifest["wallets"]["sha256"]
    assert default_manifest["data_version"] != scoped_manifest["data_version"]


def test_resume_does_not_cross_activity_scopes(tmp_path):
    """A checkpoint from one type list is not reused by another."""

    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    first = _argv(membership, out_dir, D1) + ["--activity-types", "merge"]
    assert _run(SCRIPT, first, FakeAPI(*_fixture(two_wallets=False))) == 0
    first_checkpoint = _checkpoint(out_dir)

    second_api = FakeAPI(*_fixture(two_wallets=False))
    second = _argv(membership, out_dir, D1) + ["--activity-types", "split", "--resume"]
    assert _run(SCRIPT, second, second_api) == 0

    # The scope differs, so the wallet is fetched again instead of resumed.
    assert _activity_params(second_api)
    checkpoint = _checkpoint(out_dir)
    assert checkpoint["scope_sha256"] != first_checkpoint["scope_sha256"]
    assert checkpoint["activity_types"] == ["SPLIT"]
    assert checkpoint["completed_wallets"] == [W1]


# ---------------------------------------------------------------------------
# Default transport
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, payload: dict) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None


def test_default_transport_names_the_tool_and_asks_for_json(monkeypatch):
    """The edge rejects the default urllib agent with a 403, so the UA is explicit."""

    seen: list[object] = []

    def fake_urlopen(request, timeout=None):
        seen.append(request)
        return _FakeResponse({"data": {}})

    monkeypatch.setattr(SCRIPT.urlrequest, "urlopen", fake_urlopen)
    payload = SCRIPT._default_transport()("/status", {})
    assert payload == {"data": {}}
    assert len(seen) == 1
    headers = {key.lower(): value for key, value in seen[0].header_items()}
    assert headers["user-agent"] == SCRIPT.USER_AGENT
    assert headers["accept"] == "application/json"
    assert seen[0].full_url.startswith(SCRIPT.API_BASE)


def test_snapshot_rows_without_a_wallet_field_keep_the_request_wallet(tmp_path):
    """The live snapshot row carries no address; it must not be dropped."""

    activity, snapshots = _fixture()
    stripped = {
        day: [
            {key: value for key, value in row.items() if key not in ("proxy_wallet", "wallet")}
            for row in rows
        ]
        for day, rows in snapshots.items()
    }
    api = FakeAPI(activity, stripped)
    membership = _membership(tmp_path, [W1, W2])
    out_dir = tmp_path / "out"

    assert _run(SCRIPT, _argv(membership, out_dir, f"{D1},{D2}"), api) == 0

    snap = _read(out_dir / "snapshots.parquet")
    assert snap.height == 4
    assert set(snap["wallet"].to_list()) == {W1, W2}
    assert set(snap["date"].to_list()) == {D1, D2}


def test_preserve_order_keeps_the_wallet_file_order(tmp_path, capsys):
    """Cheap wallets first is an operational need, not a statistical one."""

    membership = _membership(tmp_path, [W1, W2])
    out_dir = tmp_path / "out"
    api = FakeAPI(*_fixture())
    assert _run(SCRIPT, _argv(membership, out_dir, D1), api) == 0
    ordered = tmp_path / "ordered.json"
    ordered.write_text(json.dumps([W2, W1]), encoding="utf-8")
    assert SCRIPT._load_wallets(
        membership=None, variant=None, wallets_path=ordered, preserve_order=True
    ) == [W2, W1]
    assert SCRIPT._load_wallets(
        membership=None, variant=None, wallets_path=ordered
    ) == [W1, W2]
    assert SCRIPT._load_wallets(
        membership=None, variant=None, wallets_path=ordered, preserve_order=True
    ) == SCRIPT._load_wallets(
        membership=None, variant=None, wallets_path=ordered, preserve_order=True
    )


def test_snapshot_4xx_is_a_skipped_date_not_a_wallet_failure(tmp_path):
    """The snapshot route only serves a rolling window; a refused date must not fail the wallet."""

    activity, snapshots = _fixture()
    refused = SCRIPT.TransportError(400, "date outside the served window")
    api = FakeAPI(activity, snapshots, errors={("snapshot", W1, D1, None): [refused] * 6})
    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    assert _run(SCRIPT, _argv(membership, out_dir, f"{D1},{D2}"), api) == 0
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    checkpoint = json.loads((out_dir / "checkpoint.json").read_text(encoding="utf-8"))
    assert checkpoint["completed_wallets"] == [W1]
    assert manifest["requests"]["failed"] == []
    # The refused date is recorded and the other date is still fetched.
    assert checkpoint.get("skipped_dates") == [D1] or manifest["requests"].get("skipped_dates") == [D1]


# ---------------------------------------------------------------------------
# Parallel workers
# ---------------------------------------------------------------------------


class _OverlapProbe:
    """Transport wrapper that records the maximum number of in-flight requests.

    A call parks until ``overlap`` requests are in flight at once (or a short
    timeout expires), so a sequential run can never reach two while a pooled
    run does.
    """

    def __init__(self, inner, *, overlap=2, wait=0.25):
        self.inner = inner
        self.overlap = overlap
        self.wait = wait
        self._guard = threading.Lock()
        self.in_flight = 0
        self.max_in_flight = 0
        self._reached = threading.Event()

    def __call__(self, path, params):
        if path == "/status":
            return self.inner(path, params)
        with self._guard:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            if self.in_flight >= self.overlap:
                self._reached.set()
        try:
            self._reached.wait(self.wait)
        finally:
            with self._guard:
                self.in_flight -= 1
        return self.inner(path, params)


class _VirtualClock:
    """A clock that advances only when the rate limiter sleeps.

    The limiter's waits then become the acquisition gaps, with no real time
    spent, so a four-worker burst is measurable and deterministic.
    """

    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []
        self._guard = threading.Lock()

    def clock(self):
        with self._guard:
            return self.now

    def sleep(self, seconds):
        with self._guard:
            self.now += seconds
            self.sleeps.append(seconds)


def test_parallel_workers_produce_the_same_artifact(tmp_path):
    """Three wallets: one worker and three workers must agree byte-for-byte."""

    wallets_path = _wallets_file(tmp_path, [W1, W2, W3])
    dates = f"{D1},{D2}"
    # One transient failure: the retry counter must also match across worker counts.
    transient = [SCRIPT.TransportError(500, "boom")]
    out_dirs = {}
    for workers in (1, 3):
        out_dir = tmp_path / f"workers-{workers}"
        argv = _wallet_argv(wallets_path, out_dir, dates, "--workers", str(workers))
        api = FakeAPI(*_three_wallet_fixture(), errors={("activity", W2, None): transient})
        assert _run(SCRIPT, argv, api) == 0
        out_dirs[workers] = out_dir

    sequential = out_dirs[1]
    parallel = out_dirs[3]
    assert _read(sequential / "activity.parquet").equals(
        _read(parallel / "activity.parquet")
    )
    assert _read(sequential / "snapshots.parquet").equals(
        _read(parallel / "snapshots.parquet")
    )

    one = json.loads((sequential / "manifest.json").read_text(encoding="utf-8"))
    many = json.loads((parallel / "manifest.json").read_text(encoding="utf-8"))
    assert one["files"] == many["files"]
    assert one["wallets"]["sha256"] == many["wallets"]["sha256"]
    assert one["data_version"] == many["data_version"]
    assert one["requests"] == many["requests"]
    assert one["requests"]["retries"] == 1
    assert one["params"] == many["params"]

    first = _checkpoint(sequential)
    second = _checkpoint(parallel)
    assert first["completed_wallets"] == [W1, W2, W3]
    assert second["completed_wallets"] == [W1, W2, W3]
    assert second["completed_wallets"] == sorted(second["completed_wallets"])
    assert first["requests"]["failed"] == second["requests"]["failed"] == []


def test_parallel_workers_overlap_requests(tmp_path):
    """Two workers must have two requests in flight; one worker never does."""

    wallets_path = _wallets_file(tmp_path, [W1, W2])
    dates = f"{D1},{D2}"

    sequential = _OverlapProbe(FakeAPI(*_fixture()))
    argv = _wallet_argv(
        wallets_path, tmp_path / "sequential", dates, "--workers", "1", "--rps", "20"
    )
    assert _run(SCRIPT, argv, sequential) == 0
    assert sequential.max_in_flight == 1

    parallel = _OverlapProbe(FakeAPI(*_fixture()))
    argv = _wallet_argv(
        wallets_path, tmp_path / "parallel", dates, "--workers", "2", "--rps", "20"
    )
    assert _run(SCRIPT, argv, parallel) == 0
    assert parallel.max_in_flight >= 2


def test_parallel_failure_isolation(tmp_path):
    """One wallet exhausting its retries leaves the others complete."""

    wallets_path = _wallets_file(tmp_path, [W1, W2, W3])
    failing = [SCRIPT.TransportError(500, "boom") for _ in range(SCRIPT.MAX_ATTEMPTS + 1)]
    api = FakeAPI(*_three_wallet_fixture(), errors={("activity", W3, None): failing})
    out_dir = tmp_path / "out"
    argv = _wallet_argv(wallets_path, out_dir, D1, "--workers", "2")

    assert _run(SCRIPT, argv, api) == 1

    checkpoint = _checkpoint(out_dir)
    assert checkpoint["completed_wallets"] == [W1, W2]
    assert checkpoint["requests"]["failed"] == [W3]
    assert list(checkpoint["pending"]) == [W3]

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["requests"]["failed"] == [W3]
    assert set(_read(out_dir / "activity.parquet")["wallet"].to_list()) == {W1, W2}
    assert set(_read(out_dir / "snapshots.parquet")["wallet"].to_list()) == {W1, W2}


@pytest.mark.parametrize("workers", ["0", "9"])
def test_workers_out_of_range_exits_two(tmp_path, capsys, workers):
    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    argv = _argv(membership, out_dir, D1) + ["--workers", workers]

    assert _run(SCRIPT, argv, FakeAPI(*_fixture())) == 2
    captured = capsys.readouterr()
    assert "--workers" in captured.err
    assert captured.err.count("\n") == 1
    assert "Traceback" not in captured.err
    assert not out_dir.exists()


def test_limiter_is_shared_across_workers(tmp_path):
    """Four workers, one bucket: the waits imply at most 5 acquisitions per second."""

    wallets_path = _wallets_file(tmp_path, [W1, W2, W3])
    virtual = _VirtualClock()
    api = FakeAPI(*_three_wallet_fixture())
    argv = _wallet_argv(
        wallets_path, tmp_path / "out", f"{D1},{D2}", "--workers", "4", "--rps", "5"
    )

    assert _run(SCRIPT, argv, api, sleep=virtual.sleep, clock=virtual.clock) == 0

    interval = 1.0 / 5
    acquisitions = len(api.calls)
    # Every acquisition after the first waited a full slot: one bucket, not one
    # per worker (four per-worker limiter would let four through without a wait).
    assert len(virtual.sleeps) == acquisitions - 1
    assert all(abs(delay - interval) < 1e-9 for delay in virtual.sleeps)

    stamps = [0.0]
    for delay in virtual.sleeps:
        stamps.append(stamps[-1] + delay)
    # Half-open window with a float tolerance: accumulated 1/5 additions put the
    # sixth stamp a hair inside the naive boundary.
    for start in stamps:
        in_window = [stamp for stamp in stamps if start <= stamp < start + 1.0 - 1e-9]
        assert len(in_window) <= 5


def test_worker_backoff_does_not_stall_the_shared_limiter():
    """A connection reset must back off one worker, not advance everyone's next slot."""

    limiter = SCRIPT._RateLimiter(20, sleep=lambda _s: None)
    state = SCRIPT._RunState(
        checkpoint_path=Path("/tmp/unused-checkpoint.json"),
        wallets=[W1],
        dates=[D1],
        completed=[],
        pending={},
        counters={},
    )
    counters = SCRIPT._Counters(state)
    slept: list[float] = []
    calls = {"n": 0}

    def transport(path, params):
        calls["n"] += 1
        raise SCRIPT.TransportError(0, "connection reset")

    with pytest.raises(SCRIPT.TransportError):
        SCRIPT._request(transport, limiter, counters, "/activity", {}, backoff_sleep=slept.append)
    assert len(slept) == SCRIPT.MAX_ATTEMPTS - 1
    # Only the five acquires advanced the shared slot; the 15 s of backoff did not.
    assert limiter._next - limiter._clock() <= SCRIPT.MAX_ATTEMPTS * limiter._interval + 1e-6
    assert sum(slept) >= 15.0


def test_socket_reset_is_a_retryable_transport_error(monkeypatch):
    """A reset mid-read must not escape as a raw OSError and abort the run."""

    def boom(*_a, **_k):
        raise ConnectionResetError(104, "Connection reset by peer")

    monkeypatch.setattr(SCRIPT.urlrequest, "urlopen", boom)
    with pytest.raises(SCRIPT.TransportError) as info:
        SCRIPT._default_transport()("/activity", {"user": W1})
    assert info.value.status == 0
    assert "ConnectionResetError" in str(info.value)


def test_429_pauses_every_worker_only_briefly():
    """Retry-After backs off the offender fully; the shared schedule moves by ≤5 s."""

    limiter = SCRIPT._RateLimiter(20, sleep=lambda _s: None)
    state = SCRIPT._RunState(
        checkpoint_path=Path("/tmp/unused-checkpoint.json"),
        wallets=[W1], dates=[D1], completed=[], pending={}, counters={},
    )
    counters = SCRIPT._Counters(state)
    slept: list[float] = []
    error = SCRIPT.TransportError(429, "slow down", retry_after=60.0)

    def transport(path, params):
        raise error

    with pytest.raises(SCRIPT.TransportError):
        SCRIPT._request(transport, limiter, counters, "/activity", {}, backoff_sleep=slept.append)
    assert max(slept) == SCRIPT.RETRY_AFTER_CAP_S
    assert limiter._next - limiter._clock() <= SCRIPT.GLOBAL_429_PAUSE_S + 1e-6


def test_limiter_widens_on_429_and_eases_back_on_success():
    limiter = SCRIPT._RateLimiter(8, sleep=lambda _s: None)
    base = limiter._interval
    for _ in range(60):
        limiter.penalise()
    assert limiter._interval > base
    # It must be able to settle under the edge's 5-30 s Retry-After hints.
    assert limiter._interval >= 5.0
    assert limiter._interval <= SCRIPT.RETRY_AFTER_CAP_S
    for _ in range(400):
        limiter.reward()
    assert limiter._interval == base


def test_request_penalises_on_429_and_returns_once_on_success():
    limiter = SCRIPT._RateLimiter(20, sleep=lambda _s: None)
    state = SCRIPT._RunState(
        checkpoint_path=Path("/tmp/unused-checkpoint.json"),
        wallets=[W1], dates=[D1], completed=[], pending={}, counters={},
    )
    counters = SCRIPT._Counters(state)
    calls = {"n": 0}

    def flaky(path, params):
        calls["n"] += 1
        if calls["n"] == 1:
            raise SCRIPT.TransportError(429, "slow down", retry_after=1.0)
        return {"data": [], "pagination": {"next_cursor": None}}

    widened = limiter._interval
    payload = SCRIPT._request(flaky, limiter, counters, "/activity", {}, backoff_sleep=lambda _s: None)
    assert payload == {"data": [], "pagination": {"next_cursor": None}}
    assert calls["n"] == 2
    assert limiter._interval > widened


def test_429_on_a_snapshot_date_is_not_a_skip(tmp_path):
    """Throttling must never be recorded as a refused date; it is retried."""

    activity, snapshots = _fixture()
    slow = SCRIPT.TransportError(429, "slow down", retry_after=0.01)
    # Every attempt for D1 is a 429: the wallet must be retried, not skipped.
    api = FakeAPI(activity, snapshots, errors={("snapshot", W1, D1, None): [slow] * 12})
    membership = _membership(tmp_path, [W1])
    out_dir = tmp_path / "out"
    assert _run(SCRIPT, _argv(membership, out_dir, f"{D1},{D2}"), api) == 1
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["requests"].get("skipped_dates", []) == []
    assert W1 in manifest["requests"]["failed"]
