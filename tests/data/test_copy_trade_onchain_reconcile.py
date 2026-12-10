"""Offline tests for the on-chain reconciliation runner.

Every row is constructed here and written to ``tmp_path``: nothing reads the
network, ``var/`` or the sibling data repository, and no wall clock is used.
The fixture is a two-wallet, one-checkpoint fetch whose ledger matches one token
exactly and misses a second token by a hand-computed residual.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


import pytest

import polars as pl

from backend import config
from backend.data.copy_trade.onchain import (
    LEDGER_SCHEMA,
    normalise_activity,
    normalise_snapshots,
)

WALLET_A = "0x" + "ab" * 20
WALLET_B = "0x" + "cd" * 20
CONDITION = "0x" + "ef" * 20
TOKEN_MATCH = "1000000000000000000000000000000000000001"
TOKEN_RESIDUAL = "1000000000000000000000000000000000000002"
TOKEN_SECOND = "1000000000000000000000000000000000000003"
DAY = "2026-01-01"

SCRIPT_PREFIX = "copy_trade_onchain_reconcile:"


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_onchain_reconcile.py"
    spec = importlib.util.spec_from_file_location("htf_onchain_reconcile", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def activity_row(**overrides: object) -> dict[str, object]:
    """One activity-feed row with the API's field names (``proxy_wallet``)."""

    row: dict[str, object] = {
        "proxy_wallet": WALLET_A,
        "timestamp": 100,
        "type": "TRADE",
        "condition_id": CONDITION,
        "token_id": TOKEN_MATCH,
        "side": "BUY",
        "size": 10.0,
        "usdc_size": 5.0,
        "price": 0.5,
        "outcome_index": 0,
        "transaction_hash": "0x1",
        "event_slug": "some-event",
        "title": "Some title",
    }
    row.update(overrides)
    return row


def snapshot_row(**overrides: object) -> dict[str, object]:
    """One positions-snapshot row (the wallet is stamped by the fetch)."""

    row: dict[str, object] = {
        "wallet": WALLET_A,
        "asset": TOKEN_MATCH,
        "condition_id": CONDITION,
        "outcome": "Yes",
        "size": 10.0,
        "avg_price": 0.5,
        "cost_basis": 5.0,
        "value": 5.0,
    }
    row.update(overrides)
    return row


#: WALLET_A: TOKEN_MATCH +10 (matches), TOKEN_RESIDUAL +4 −1 = 3 against 5.
#: WALLET_B: TOKEN_SECOND +2 (matches).
ACTIVITY_ROWS: list[dict[str, object]] = [
    activity_row(timestamp=100, transaction_hash="0x1"),
    activity_row(
        token_id=TOKEN_RESIDUAL,
        size=4.0,
        usdc_size=2.0,
        timestamp=200,
        transaction_hash="0x2",
    ),
    activity_row(
        token_id=TOKEN_RESIDUAL,
        side="SELL",
        size=1.0,
        usdc_size=0.5,
        timestamp=300,
        transaction_hash="0x3",
    ),
    activity_row(
        proxy_wallet=WALLET_B,
        token_id=TOKEN_SECOND,
        size=2.0,
        usdc_size=1.0,
        timestamp=400,
        transaction_hash="0x4",
    ),
]

SNAPSHOT_ROWS: list[dict[str, object]] = [
    snapshot_row(),
    snapshot_row(asset=TOKEN_RESIDUAL, size=5.0, value=2.5),
    snapshot_row(
        wallet=WALLET_B, asset=TOKEN_SECOND, size=2.0, value=1.0
    ),
]

MANIFEST: dict[str, object] = {
    "schema": "copy_trade_onchain_fetch_v1",
    "api": {
        "base": "https://data-api.polymarket.com/v2",
        "status": {"reachable": True, "polls": 2},
    },
    "params": {
        "start": 1,
        "dates": [DAY],
        "rps": 1,
        "membership": "consistency",
        "variant": None,
        "max_wallets": None,
    },
    "wallets": {"count": 2, "sha256": "a" * 64},
    "requests": {"activity_pages": 2, "snapshot_pages": 2, "retries": 0, "failed": []},
    "files": {
        "activity.parquet": {"rows": 4, "bytes": 101, "sha256": "b" * 64},
        "snapshots.parquet": {"rows": 3, "bytes": 202, "sha256": "c" * 64},
    },
    "fetched_at": "2026-12-08T00:00:00Z",
    "data_version": "d" * 64,
}


def _write_inputs(
    directory: Path,
    *,
    activity_rows: list[dict[str, object]] | None = None,
    snapshot_rows: list[dict[str, object]] | None = None,
    manifest: dict[str, object] | None = None,
) -> dict[str, Path]:
    """Write the parquet pair and manifest, all derived from the fixtures."""

    directory.mkdir(parents=True, exist_ok=True)
    activity = normalise_activity(
        ACTIVITY_ROWS if activity_rows is None else activity_rows
    )
    snapshots = normalise_snapshots(
        SNAPSHOT_ROWS if snapshot_rows is None else snapshot_rows, date=DAY
    )
    paths = {
        "activity": directory / "activity.parquet",
        "snapshots": directory / "snapshots.parquet",
        "manifest": directory / "manifest.json",
        "output": directory / "out" / "ledger.json",
        "note": directory / "out" / "ledger_note.md",
    }
    activity.write_parquet(paths["activity"])
    snapshots.write_parquet(paths["snapshots"])
    paths["manifest"].write_text(
        json.dumps(MANIFEST if manifest is None else manifest, sort_keys=True),
        encoding="utf-8",
    )
    return paths


@pytest.fixture()
def paths(tmp_path: Path) -> dict[str, Path]:
    return _write_inputs(tmp_path)


def _argv(
    paths: dict[str, Path],
    *,
    tape: Path | None = None,
    token_map: Path | None = None,
    **overrides: Path,
) -> list[str]:
    selected = {**paths, **overrides}
    args = [
        "--activity",
        str(selected["activity"]),
        "--snapshots",
        str(selected["snapshots"]),
        "--manifest",
        str(selected["manifest"]),
        "--output",
        str(selected["output"]),
        "--note",
        str(selected["note"]),
    ]
    if tape is not None:
        args.extend(["--tape", str(tape)])
    if token_map is not None:
        args.extend(["--token-map", str(token_map)])
    return args


def _run(script, paths: dict[str, Path], **overrides: Path) -> int:
    return script.main(_argv(paths, **overrides))


def test_happy_path_writes_the_exact_artifact(script, paths):
    assert _run(script, paths) == 0

    raw = paths["output"].read_bytes()
    assert raw.endswith(b"\n")
    artifact = json.loads(raw)

    assert list(artifact) == ["fetch", "inputs", "report", "schema", "trade_source"]
    assert artifact["schema"] == script.ARTIFACT_SCHEMA
    assert artifact["trade_source"] == "activity"
    assert artifact["fetch"] == {
        "data_version": "d" * 64,
        "wallets_sha256": "a" * 64,
        "fetched_at": "2026-12-08T00:00:00Z",
        "api": {
            "base": "https://data-api.polymarket.com/v2",
            "status": {"reachable": True, "polls": 2},
        },
        "dates": [DAY],
        "files": {
            "activity.parquet": {"rows": 4, "bytes": 101, "sha256": "b" * 64},
            "snapshots.parquet": {"rows": 3, "bytes": 202, "sha256": "c" * 64},
        },
    }
    assert artifact["inputs"] == {
        "activity_rows": 4,
        "snapshot_rows": 3,
        "wallets": 2,
        "dates": 1,
    }

    report = artifact["report"]
    assert report["schema"] == LEDGER_SCHEMA
    assert report["wallets"] == 2
    assert report["dates"] == 1
    assert report["checkpoints"] == 2

    summary = report["summary"]
    # WALLET_A: 10 + 3 = 13 ledger shares, 10 + 5 = 15 snapshot shares.
    # WALLET_B: 2 and 2.  Residuals: 0, -2, 0.
    assert summary["ledger_shares"] == pytest.approx(15.0)
    assert summary["snapshot_shares"] == pytest.approx(17.0)
    assert summary["signed_residual_shares"] == pytest.approx(-2.0)
    assert summary["abs_residual_shares"] == pytest.approx(2.0)
    assert summary["unexplained_fraction"] == pytest.approx(2.0 / 17.0)
    assert summary["matched_tokens"] == 3
    assert summary["ledger_only_tokens"] == 0
    assert summary["snapshot_only_tokens"] == 0
    assert summary["by_type"] == {
        "TRADE": {"rows": 4, "shares": pytest.approx(15.0)},
    }
    assert [row["token_id"] for row in report["worst_tokens"]] == [TOKEN_RESIDUAL]

    note = paths["note"].read_text(encoding="utf-8")
    assert note.splitlines()[0] == (
        "# On-chain wallet reconciliation — 2 wallets, 1 checkpoints"
    )
    assert "- Wallets: 2" in note
    assert "- Checkpoints (`dates`): 1" in note
    assert "- Activity rows: 4" in note
    assert "- Snapshot rows: 3" in note
    assert "not a profitability claim" in note
    worst_row = (
        f"| {WALLET_A} | {DAY} | {TOKEN_RESIDUAL} "
        "| 3.000000 | 5.000000 | -2.000000 |"
    )
    assert worst_row in note
    assert "| Unexplained fraction | 0.117647 |" in note


def test_two_runs_are_byte_identical(script, tmp_path):
    first = _write_inputs(tmp_path / "first")
    second = _write_inputs(tmp_path / "second")
    assert _run(script, first) == 0
    assert _run(script, second) == 0

    assert first["output"].read_bytes() == second["output"].read_bytes()
    assert first["note"].read_text(encoding="utf-8") == second["note"].read_text(
        encoding="utf-8"
    )
    # The artifact carries no clock of its own: only the fetch's ``fetched_at``.
    artifact = json.loads(first["output"].read_bytes())
    assert "2026-12-08T00:00:00Z" in json.dumps(artifact["fetch"])


def test_missing_activity_file_exits_two_with_one_line(script, paths, tmp_path, capsys):
    missing = tmp_path / "absent" / "activity.parquet"
    assert not missing.exists()

    assert _run(script, paths, activity=missing) == 2

    captured = capsys.readouterr()
    lines = captured.err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith(SCRIPT_PREFIX)
    assert "activity file not found" in lines[0]
    assert str(missing) in lines[0]
    assert captured.out == ""
    assert not paths["output"].exists()
    assert not paths["note"].exists()


def test_wrong_manifest_schema_exits_two(script, paths, tmp_path, capsys):
    wrong = tmp_path / "wrong_manifest.json"
    wrong.write_text(
        json.dumps({**MANIFEST, "schema": "copy_trade_onchain_fetch_v0"}),
        encoding="utf-8",
    )

    assert _run(script, paths, manifest=wrong) == 2

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith(SCRIPT_PREFIX)
    assert "copy_trade_onchain_fetch_v1" in lines[0]
    assert not paths["output"].exists()


def test_empty_snapshots_exits_two_naming_the_file(
    script, paths, tmp_path, capsys
):
    empty = tmp_path / "empty_snapshots.parquet"
    normalise_snapshots([], date=DAY).write_parquet(empty)

    assert _run(script, paths, snapshots=empty) == 2

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith(SCRIPT_PREFIX)
    assert "snapshots file has no rows" in lines[0]
    assert str(empty) in lines[0]
    assert not paths["output"].exists()


def test_null_snapshot_sizes_render_dash_for_unexplained_fraction(
    script, tmp_path
):
    """A non-empty snapshot with no numeric size leaves the fraction ``None``."""

    null_rows = [
        snapshot_row(size=None, value=None),
        snapshot_row(asset=TOKEN_RESIDUAL, size=None, value=None),
        snapshot_row(wallet=WALLET_B, asset=TOKEN_SECOND, size=None, value=None),
    ]
    paths = _write_inputs(tmp_path, snapshot_rows=null_rows)

    assert _run(script, paths) == 0

    artifact = json.loads(paths["output"].read_bytes())
    assert artifact["report"]["summary"]["unexplained_fraction"] is None
    note = paths["note"].read_text(encoding="utf-8")
    assert "| Unexplained fraction | — |" in note


def test_none_fraction_renders_as_dash(script, paths):
    assert _run(script, paths) == 0
    artifact = json.loads(paths["output"].read_bytes())
    artifact["report"]["summary"]["unexplained_fraction"] = None

    note = script._render_note(artifact)
    row = next(
        line
        for line in note.splitlines()
        if line.startswith("| Unexplained fraction |")
    )
    assert row == "| Unexplained fraction | — |"


def test_worst_token_table_is_capped_at_ten(script, paths):
    assert _run(script, paths) == 0
    artifact = json.loads(paths["output"].read_bytes())
    template = dict(artifact["report"]["worst_tokens"][0])
    artifact["report"]["worst_tokens"] = [
        {
            **template,
            "token_id": f"{index}",
            "ledger_shares": float(index + 1),
            "snapshot_shares": 0.0,
            "residual_shares": float(index + 1),
        }
        for index in range(12)
    ]

    note = script._render_note(artifact)
    rows = [
        line
        for line in note.splitlines()
        if line.startswith(f"| {WALLET_A} | {DAY} | ")
    ]
    assert len(rows) == 10
    assert rows[0].endswith("| 1.000000 | 0.000000 | 1.000000 |")


# ---------------------------------------------------------------------------
# Tape-sourced trades
# ---------------------------------------------------------------------------

TAPE_CONDITION = "0x" + "12" * 20
TAPE_OTHER_CONDITION = "0x" + "34" * 20
TAPE_YES = "4" + "0" * 39
TAPE_NO = "4" + "0" * 38 + "1"


def _write_tape_inputs(directory: Path) -> dict[str, Path]:
    """A scoped feed with SPLIT only, a snapshot, the tape and the token map."""

    split_rows = [
        activity_row(
            type="SPLIT",
            condition_id=TAPE_CONDITION,
            token_id=TAPE_YES,
            side="",
            size=4.0,
            usdc_size=None,
            price=None,
            timestamp=50,
            transaction_hash="0xs1",
        ),
        activity_row(
            type="SPLIT",
            condition_id=TAPE_CONDITION,
            token_id=TAPE_NO,
            side="",
            size=4.0,
            usdc_size=None,
            price=None,
            timestamp=50,
            transaction_hash="0xs2",
        ),
    ]
    snapshot_rows = [
        snapshot_row(
            asset=TAPE_YES,
            condition_id=TAPE_CONDITION,
            outcome="Yes",
            size=10.0,
            value=5.0,
        ),
        snapshot_row(
            asset=TAPE_NO,
            condition_id=TAPE_CONDITION,
            outcome="No",
            size=4.0,
            value=0.4,
        ),
    ]
    paths = _write_inputs(
        directory, activity_rows=split_rows, snapshot_rows=snapshot_rows
    )

    tape = pl.DataFrame(
        [
            {
                "wallet": WALLET_A,
                "condition_id": TAPE_CONDITION,
                "token_symbol": "YES",
                "side": "BUY",
                "timestamp": 100,
                "exec_price": 0.5,
                "cost_usd": 3.0,
                "signed_tokens": 6.0,
                "tx_fingerprint": "0xt1",
                "log_index": 0,
            },
            {
                "wallet": WALLET_A,
                "condition_id": TAPE_OTHER_CONDITION,
                "token_symbol": "YES",
                "side": "BUY",
                "timestamp": 200,
                "exec_price": 0.5,
                "cost_usd": 1.0,
                "signed_tokens": 2.0,
                "tx_fingerprint": "0xt2",
                "log_index": 1,
            },
        ],
        schema_overrides={
            "wallet": pl.Utf8,
            "condition_id": pl.Utf8,
            "token_symbol": pl.Utf8,
            "side": pl.Utf8,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "cost_usd": pl.Float64,
            "signed_tokens": pl.Float64,
            "tx_fingerprint": pl.Utf8,
            "log_index": pl.Int64,
        },
    )
    token_map = pl.DataFrame(
        [
            {
                "condition_id": TAPE_CONDITION,
                "token_id": TAPE_YES,
                "outcome_index": 0,
                "outcome": "Yes",
                "neg_risk": False,
            },
            {
                "condition_id": TAPE_CONDITION,
                "token_id": TAPE_NO,
                "outcome_index": 1,
                "outcome": "No",
                "neg_risk": False,
            },
        ],
        schema_overrides={
            "condition_id": pl.Utf8,
            "token_id": pl.Utf8,
            "outcome_index": pl.Int32,
            "outcome": pl.Utf8,
            "neg_risk": pl.Boolean,
        },
    )
    paths["tape"] = directory / "tape.parquet"
    paths["token_map"] = directory / "token_map.parquet"
    tape.write_parquet(paths["tape"])
    token_map.write_parquet(paths["token_map"])
    return paths


def test_tape_trades_close_the_scoped_feed_gap(script, tmp_path):
    paths = _write_tape_inputs(tmp_path)

    # Without the tape the feed carries only the SPLIT: 4 YES against a
    # snapshot of 10, so the missing acquisition is a visible 6-share residual.
    assert _run(script, paths) == 0
    baseline = json.loads(paths["output"].read_bytes())
    assert baseline["trade_source"] == "activity"
    assert "tape_trades" not in baseline
    assert baseline["report"]["summary"]["abs_residual_shares"] == pytest.approx(6.0)
    assert baseline["report"]["summary"]["unexplained_fraction"] == pytest.approx(6.0 / 14.0)

    # With the tape the 6-share BUY closes the gap exactly.
    assert (
        _run(script, paths, tape=paths["tape"], token_map=paths["token_map"]) == 0
    )
    artifact = json.loads(paths["output"].read_bytes())

    assert list(artifact) == [
        "fetch",
        "inputs",
        "limitations",
        "report",
        "schema",
        "tape_trades",
        "trade_source",
    ]
    assert artifact["trade_source"] == "tape"
    assert artifact["inputs"]["activity_rows"] == 3
    assert artifact["tape_trades"] == {
        "rows": 1,
        "unmapped_rows": 1,
        "unmapped_conditions": [TAPE_OTHER_CONDITION],
    }
    assert artifact["limitations"] == [script.TAPE_LIMITATION]
    assert "wallet-to-wallet transfer" in artifact["limitations"][0]

    summary = artifact["report"]["summary"]
    assert summary["abs_residual_shares"] == pytest.approx(0.0)
    assert summary["unexplained_fraction"] == pytest.approx(0.0)
    assert summary["by_type"]["TRADE"] == {"rows": 1, "shares": pytest.approx(6.0)}
    assert summary["by_type"]["SPLIT"] == {"rows": 2, "shares": pytest.approx(8.0)}

    note = paths["note"].read_text(encoding="utf-8")
    assert "- Trade source: `tape`" in note
    assert "## Tape-sourced trades" in note
    assert "- Mapped trade rows: 1" in note
    assert "- Unmapped rows dropped: 1" in note
    assert f"`{TAPE_OTHER_CONDITION}`" in note
    assert script.TAPE_LIMITATION in note


def test_tape_run_is_byte_identical(script, tmp_path):
    first = _write_tape_inputs(tmp_path / "first")
    second = _write_tape_inputs(tmp_path / "second")

    for paths in (first, second):
        assert _run(script, paths, tape=paths["tape"], token_map=paths["token_map"]) == 0

    assert first["output"].read_bytes() == second["output"].read_bytes()
    assert first["note"].read_text(encoding="utf-8") == second["note"].read_text(
        encoding="utf-8"
    )


def test_tape_without_token_map_exits_two(script, paths, capsys):
    assert _run(script, paths, tape=paths["activity"]) == 2

    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1
    assert "--tape and --token-map must be given together" in lines[0]
    assert not paths["output"].exists()


def test_tape_refuses_activity_with_trade_rows(script, tmp_path):
    paths = _write_tape_inputs(tmp_path)

    # The activity file already carries a TRADE row (a fetch without
    # --exclude-trades); folding the tape in would count every trade twice.
    split_frame = pl.read_parquet(paths["activity"])
    trade_frame = normalise_activity(
        [
            activity_row(
                type="TRADE",
                condition_id=TAPE_CONDITION,
                token_id=TAPE_YES,
                side="BUY",
                size=6.0,
                usdc_size=3.0,
                price=0.5,
                timestamp=100,
                transaction_hash="0xt1",
            )
        ]
    )
    pl.concat([split_frame, trade_frame], how="diagonal_relaxed").write_parquet(
        paths["activity"]
    )

    args = script.build_parser().parse_args(
        _argv(paths, tape=paths["tape"], token_map=paths["token_map"])
    )
    with pytest.raises(script.ReconcileError) as error:
        script.run(args)

    assert "--exclude-trades" in str(error.value)
    assert not paths["output"].exists()
