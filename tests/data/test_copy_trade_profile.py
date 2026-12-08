"""Bounded stage profiler: artifact shape, determinism and argument handling.

Every frame here is synthetic and written under ``tmp_path``.  No test reads the
real tape, the sibling data repository or anything under ``var/``.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import polars as pl
import pytest

from backend import config

STAGES = [
    "load_events",
    "prepare_events",
    "print_index",
    "sell_index",
    "price_path_index",
    "window_lookups",
    "exit_scans",
    "portfolio_report",
]
WALLET_A = "0x" + "aa" * 20
WALLET_B = "0x" + "bb" * 20
TOP_LEVEL_KEYS = {"schema", "events_path", "sample", "environment", "stages", "counts"}
ENVIRONMENT_KEYS = {"python", "platform", "cpu_count"}


def _load_script():
    path = Path(config.ROOT) / "scripts" / "copy_trade_profile.py"
    spec = importlib.util.spec_from_file_location("htf_copy_trade_profile", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def script():
    return _load_script()


def _epoch(text: str) -> int:
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


def _event(
    *,
    wallet: str,
    condition: str,
    token: str,
    side: str,
    timestamp: int,
    price: float,
    cost: float = 1_000.0,
) -> dict[str, Any]:
    return {
        "wallet": wallet,
        "condition_id": condition,
        "token_symbol": token,
        "side": side,
        "timestamp": timestamp,
        "exec_price": price,
        "cost_usd": cost if side == "BUY" else -cost,
        "yes_settlement": 1.0,
        "token_settlement": 1.0,
        "settlement_known": True,
        "resolved_ts": None,
    }


def _rows() -> list[dict[str, Any]]:
    base = _epoch("2026-01-02T15:00:00Z")
    rows: list[dict[str, Any]] = [
        # cond-1 YES: entry 0.50, then a 0.30 print that trips a 20% stop.
        _event(
            wallet=WALLET_A,
            condition="cond-1",
            token="YES",
            side="BUY",
            timestamp=base,
            price=0.50,
        ),
        _event(
            wallet=WALLET_B,
            condition="cond-1",
            token="YES",
            side="BUY",
            timestamp=base + 60,
            price=0.45,
        ),
        _event(
            wallet=WALLET_A,
            condition="cond-1",
            token="YES",
            side="BUY",
            timestamp=base + 120,
            price=0.30,
        ),
        # cond-1 NO: a single print, no stop trigger.
        _event(
            wallet=WALLET_B,
            condition="cond-1",
            token="NO",
            side="BUY",
            timestamp=base + 30,
            price=0.55,
        ),
        # cond-2 YES: entry 0.40, then 0.31 (a 22.5% drop) trips the stop.
        _event(
            wallet=WALLET_A,
            condition="cond-2",
            token="YES",
            side="BUY",
            timestamp=base + 240,
            price=0.40,
        ),
        _event(
            wallet=WALLET_B,
            condition="cond-2",
            token="YES",
            side="BUY",
            timestamp=base + 300,
            price=0.31,
        ),
        # Copied-wallet sells: they feed the wallet list, never the print index.
        _event(
            wallet=WALLET_A,
            condition="cond-1",
            token="YES",
            side="SELL",
            timestamp=base + 180,
            price=0.35,
        ),
        _event(
            wallet=WALLET_B,
            condition="cond-2",
            token="YES",
            side="SELL",
            timestamp=base + 360,
            price=0.32,
        ),
    ]
    return rows


@pytest.fixture()
def events_path(tmp_path: Path) -> Path:
    frame = pl.DataFrame(
        _rows(),
        schema={
            "wallet": pl.String,
            "condition_id": pl.String,
            "token_symbol": pl.String,
            "side": pl.String,
            "timestamp": pl.Int64,
            "exec_price": pl.Float64,
            "cost_usd": pl.Float64,
            "yes_settlement": pl.Float64,
            "token_settlement": pl.Float64,
            "settlement_known": pl.Boolean,
            "resolved_ts": pl.Int64,
        },
    )
    path = tmp_path / "events.parquet"
    frame.write_parquet(path)
    return path


def _run(script, events_path: Path, output: Path, *extra: str) -> int:
    return script.main(
        ["--events", str(events_path), "--output", str(output), *extra]
    )


def test_profile_writes_every_stage(script, events_path, tmp_path):
    output = tmp_path / "bench.json"
    assert _run(script, events_path, output, "--sample", "5") == 0

    artifact = json.loads(output.read_text(encoding="utf-8"))
    assert artifact["schema"] == "copy_trade_profile.v1"
    assert artifact["sample"] == 5
    assert [stage["stage"] for stage in artifact["stages"]] == STAGES
    assert all(stage["seconds"] >= 0 for stage in artifact["stages"])
    for name in ("prints", "sells", "conditions", "tokens", "trades"):
        assert isinstance(artifact["counts"][name], int)
        assert artifact["counts"][name] >= 0
    # Counts are measured lengths, not estimates: 6 BUY prints, 2 SELL prints.
    assert artifact["counts"]["prints"] == 6
    assert artifact["counts"]["sells"] == 2
    assert artifact["counts"]["conditions"] == 2
    assert artifact["counts"]["tokens"] == 3
    assert artifact["counts"]["trades"] >= 1


def test_profile_is_deterministic_in_shape(script, events_path, tmp_path):
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    assert _run(script, events_path, first, "--sample", "5") == 0
    assert _run(script, events_path, second, "--sample", "5") == 0

    left = json.loads(first.read_text(encoding="utf-8"))
    right = json.loads(second.read_text(encoding="utf-8"))
    assert set(left) == set(right)
    assert [stage["stage"] for stage in left["stages"]] == [
        stage["stage"] for stage in right["stages"]
    ]
    assert left["counts"] == right["counts"]
    assert left["environment"] == right["environment"]


def test_profile_artifact_records_no_wall_clock(script, events_path, tmp_path):
    output = tmp_path / "bench.json"
    assert _run(script, events_path, output, "--sample", "5") == 0

    artifact = json.loads(output.read_text(encoding="utf-8"))
    assert set(artifact) == TOP_LEVEL_KEYS
    assert set(artifact["environment"]) == ENVIRONMENT_KEYS
    assert set(artifact["counts"]) == {
        "prints",
        "sells",
        "conditions",
        "tokens",
        "trades",
    }
    assert set(artifact["stages"][0]) == {"stage", "seconds"}
    assert Path(artifact["events_path"]).is_absolute()
    assert artifact["events_path"] == str(events_path.resolve())


def test_profile_rejects_a_missing_events_file(script, tmp_path, capsys):
    missing = tmp_path / "absent.parquet"
    output = tmp_path / "bench.json"
    assert _run(script, missing, output) == 2

    captured = capsys.readouterr()
    assert captured.err.strip() == f"copy_trade_profile: cannot read events: {missing}"
    assert not output.exists()


def test_profile_requires_a_positive_sample(script, events_path, tmp_path):
    output = tmp_path / "bench.json"
    assert _run(script, events_path, output, "--sample", "0") == 2
    assert not output.exists()
